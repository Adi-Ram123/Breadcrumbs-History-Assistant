"""Grouped cross-validation on TRAIN for the LTR head (the LightGBM LTR recipe), graded labels, final dev check.

Labels (integer relevance for lambdarank):
  3  an expected entry that also meets the narrow target (time_only with a part of day or a site hint)
  2  an expected entry (when there is no narrow target, every expected entry is 2)
  1  the same page (or query) as an expected entry at another time, or inside the question's window but not expected
  0  everything else
binary objective: label >= 2 is positive.

Folds: GroupKFold over groups (history month of `now`) x (hash bucket of the target page), then every training
question that shares an answer key with the held-out fold is purged (keys = target pages / queries; for
time_only and dated order, which target a time, the expected entry ids). So no fold shares an answer with
the questions it is scored on, and month-level templates (the same `now`, the same windows) stay apart.
Early stopping uses an inner held-out set of training groups (by target-key hash), never the scored fold.

usage:
  uv run python -m breadcrumbs_ml.ltr.cv search --ce gte-reranker-modernbert-base-stock --configs C.jsonl --out R.jsonl
  uv run python -m breadcrumbs_ml.ltr.cv final --ce ... --config '{...}' --save ml/models/reranker/<new> --dev
"""

import argparse
import hashlib
import json
import pickle
import time
from collections import defaultdict
from datetime import datetime
from multiprocessing import get_context
from pathlib import Path
from zoneinfo import ZoneInfo

import lightgbm as lgb
import numpy as np
from sklearn.model_selection import GroupKFold

from app.index.urls import normalize_url
from breadcrumbs_ml.eval.app_eval import metrics
from breadcrumbs_ml.ltr.data import read_pools
from breadcrumbs_ml.ltr.features import NAMES, featurize
from breadcrumbs_ml.ltr.train import record

MONOTONE: dict[str, int] = {}
FEATURIZER = "generic"

ANSWERABLE = ["topic", "topic_time", "kind", "site", "frequency", "order", "time_only", "vague"]
GEN = Path("data/ltr/gen")
DEFAULT_TRAIN = [GEN / "train", GEN / "varied"]  # no no-answer category (owner, 23:20): the app always answers
POOL = (50, 14, 10, 5, 60, 3, 8, 5, 10, 3)  # k, D, M, E, D2, E2, HOSTS, PER_HOST, MEAN, BLOCK: the captured superset
BASE = dict(n_estimators=1000, learning_rate=0.05, num_leaves=15, min_child_samples=20, subsample=0.8,
            subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, lambdarank_truncation_level=10, verbose=-1)


def _h(s: str) -> int:
    return int(hashlib.sha1(s.encode()).hexdigest()[:8], 16)


def page_key(kind: str, url: str, query: str | None) -> str:
    return f"s|{query}" if kind == "search" else f"v|{normalize_url(url)}"


def id_pages(visits: Path) -> dict[str, str]:
    from breadcrumbs_ml.training.build_questions import History

    hist = History([json.loads(x) for x in visits.read_text().splitlines() if x.strip()], "America/Chicago")
    return {e["id"]: page_key(e["kind"], e["url"], e["query"]) for e in hist.e}


def answer_keys(q: dict, idp: dict[str, str]) -> set[str]:
    if q["type"] == "time_only" or (q["type"] == "order" and q.get("range")):
        return set(q["expected_ids"])
    return {idp.get(i, i) for i in q["expected_ids"]}


def graded(q: dict) -> np.ndarray:
    cands, exp = q["cands"], set(q["expected_ids"])
    pages = {page_key(c.kind, c.url, c.query) for c in cands if c.id in exp}
    lo = hi = None
    if q.get("range"):
        lo, hi = (datetime.fromisoformat(x).timestamp() * 1000 for x in q["range"])
    narrow = set(q.get("narrow_ids") or [])
    y = np.zeros(len(cands), dtype=int)
    for i, c in enumerate(cands):
        if c.id in exp:
            y[i] = 3 if c.id in narrow else 2
        elif page_key(c.kind, c.url, c.query) in pages or (lo is not None and lo <= c.visit_time_ms < hi):
            y[i] = 1
    return y


def subset(q: dict, k: int, d: int, m: int, e: int = 0, d2: int = 0, e2: int = 0, hosts: int = 0, per_host: int = 0,
           mean: int = 0, block: int = 0, bfirst: int = 0, recent: int = 20) -> np.ndarray:
    """Which captured candidates a smaller generic pool keeps: top k by meaning, the `recent` latest, and by the
    capture's source tags (data.generic_extra_pool) the m latest / e earliest of each of the last d days, the e2
    earliest of each older day up to d2 days back, and the per_host latest of the `hosts` most similar hosts.
    Exact, because each source's entries are ranked inside the source."""
    cands, tags = q["cands"], q.get("tags") or {}
    fs = np.array([c.first_stage_score if c.first_stage_score is not None else -1 for c in cands])
    t = np.array([c.visit_time_ms for c in cands], dtype=float)
    keep = np.zeros(len(cands), dtype=bool)
    keep[np.argsort(-fs, kind="stable")[:k]] = True
    keep[np.argsort(-t, kind="stable")[:recent]] = True
    for j, c in enumerate(cands):
        for src, a, b in tags.get(c.id, []):
            if (src == "late" and a < d and b < m) or (src == "early" and ((a < d and b < e) or (d <= a < d2 and b < e2))) \
                    or (src == "host" and a < hosts and b < per_host) or (src == "mean" and a < d and b < mean) \
                    or (src == "block" and a < d and b < block) or (src == "bfirst" and a < d and b < bfirst):
                keep[j] = True
    return keep


def load(root: Path, ce: str, pool: tuple | None = None) -> list[dict]:
    pools = read_pools(root)
    n_all = sum(len(q["cands"]) for q in pools)
    scores = np.zeros(n_all, dtype=np.float32) if ce == "zero" else np.load(root / "scores" / f"{ce}.npy")
    i = 0
    for q in pools:
        n = len(q["cands"])
        ce_q = scores[i : i + n].astype(float)
        i += n
        if pool is not None:
            keep = subset(q, *pool)
            q["cands"] = [c for c, ok in zip(q["cands"], keep) if ok]
            ce_q = ce_q[keep]
        q["ce"] = ce_q
        q["X"] = featurize(q["question"], q["cands"], list(ce_q), datetime.fromisoformat(q["now"]), q["tz"])
        exp = set(q["expected_ids"])
        q["y"] = np.array([int(c.id in exp) for c in q["cands"]])
    assert i == len(scores), (i, len(scores))
    return pools


def load_all(roots: list[Path], ce: str, cache_dir: Path = Path("data/runs/cache"), pool=None) -> list[dict]:
    """Pools + generic features + graded labels, cached per (root, ce, pool)."""
    out = []
    idp = None
    for root in roots:
        if not (root / "pools.jsonl").exists():
            print("skip (no pools)", root)
            continue
        tag = hashlib.sha1(f"{root.resolve()}|{ce}|{FEATURIZER}|{len(NAMES)}|{pool}".encode()).hexdigest()[:12]
        f = cache_dir / f"{root.name}-{tag}.pkl"
        if f.exists():
            qs = pickle.loads(f.read_bytes())
        else:
            qs = load(root, ce, pool)
            idp = idp or id_pages(Path("data/private/synth/visits.jsonl"))
            for q in qs:
                q["g"] = graded(q)
                q["keys"] = answer_keys(q, idp)
                q["source"] = "varied" if q.get("writer") == "qwen-varied" else "fixed"
                if q.get("narrow_ids"):  # scored on the narrow answers (the stress set accepts about one)
                    q["window_ids"], q["expected_ids"] = q["expected_ids"], q["narrow_ids"]
            cache_dir.mkdir(parents=True, exist_ok=True)
            f.write_bytes(pickle.dumps(qs))
        out += [q for q in qs if q["type"] != "no_answer"]
    return out


def folds(qs: list[dict], k: int = 6) -> list[tuple[np.ndarray, np.ndarray]]:
    groups = [f"{q['now'][:7]}-{_h(min(q['keys']) if q['keys'] else q['id']) % 2}" for q in qs]
    out = []
    for tr, te in GroupKFold(n_splits=k).split(np.zeros(len(qs)), groups=groups):
        held = set().union(*(qs[i]["keys"] for i in te))
        tr = np.array([i for i in tr if not (qs[i]["keys"] & held)])
        out.append((tr, te))
    return out


def _labels(q: dict, objective: str) -> np.ndarray:
    return (q["g"] >= 2).astype(int) if objective == "binary" else q["g"]


def fit(qs: list[dict], keep: list[int], cfg: dict, seed: int = 0, early: bool = True):
    """LGBMRanker on rows sorted by question with matching group sizes; early stopping on an inner grouped set."""
    obj = cfg.get("objective", "binary")
    params = {**BASE, **{k: v for k, v in cfg.items() if k not in ("objective", "drop", "n_iter")}}
    if obj != "lambdarank":
        params = {k: v for k, v in params.items() if not k.startswith("lambdarank")}
    if obj == "binary":
        params.pop("label_gain", None)
    use = [q for q in qs if len(q["g"]) and (obj == "binary" or q["g"].max() >= 2)]
    inner = [(_h(min(q["keys"]) if q["keys"] else q["id"]) % 7 == 0) for q in use] if early else [False] * len(use)
    trn = [q for q, e in zip(use, inner) if not e]
    val = [q for q, e in zip(use, inner) if e and q["g"].max() >= 2]
    names = [NAMES[i] for i in keep]
    mono = [MONOTONE.get(n, 0) for n in names]
    m = lgb.LGBMRanker(objective=obj, random_state=seed, monotone_constraints=mono, **params)
    if not early:
        m.set_params(n_estimators=cfg.get("n_iter", 300))
    X = np.vstack([q["X"][:, keep] for q in trn])
    y = np.concatenate([_labels(q, obj) for q in trn])
    kw = {}
    if early and val:
        kw = dict(eval_set=[(np.vstack([q["X"][:, keep] for q in val]), np.concatenate([_labels(q, obj) for q in val]))],
                  eval_group=[[len(q["g"]) for q in val]], eval_metric=["ndcg", "map"], eval_at=[5, 1],
                  callbacks=[lgb.early_stopping(50, first_metric_only=True, verbose=False)])
        m.set_params(metric="ndcg", eval_at=[5, 1])  # ndcg@5 first: it drives early stopping
    m.fit(X, y, group=[len(q["g"]) for q in trn], feature_name=names, **kw)
    return m


def predict(m, X: np.ndarray) -> np.ndarray:
    if len(X) == 0:
        return np.zeros(0)
    it = m.best_iteration_ if getattr(m, "best_iteration_", None) else None
    return m.booster_.predict(X, raw_score=True, num_iteration=it)


def summarize(recs: list[dict]) -> dict:
    m = metrics(recs, None, 50)
    r1 = {t: m[t]["R@1"] for t in ANSWERABLE if t in m}
    return {"R@1": r1, "R@5": {t: m[t]["R@5"] for t in ANSWERABLE if t in m}, "macro": float(np.mean(list(r1.values())))}


_QS: list[dict] = []
_FOLDS: list = []


def _run_fold(args):
    f, cfg, keep = args
    tr, te = _FOLDS[f]
    m = fit([_QS[i] for i in tr], keep, cfg, seed=f)
    test = [(i, predict(m, _QS[i]["X"][:, keep])) for i in te]
    rng = np.random.default_rng(f)  # in-sample on a sample of the training questions (the overfit measure)
    ins = [record(_QS[i], predict(m, _QS[i]["X"][:, keep])) for i in rng.choice(tr, min(1500, len(tr)), replace=False)]
    return f, test, summarize([r for r in ins if r["type"] != "no_answer"]), int(m.best_iteration_ or m.n_estimators)


def cv(qs: list[dict], cfg: dict, k: int = 6, procs: int = 6) -> dict:
    global _QS, _FOLDS
    _QS, _FOLDS = qs, folds(qs, k)
    drop = set(cfg.get("drop", []))
    keep = [i for i, n in enumerate(NAMES) if n not in drop]
    with get_context("fork").Pool(min(procs, k)) as pool:
        res = pool.map(_run_fold, [(f, cfg, keep) for f in range(k)])
    oof = [None] * len(qs)
    per_fold, ins, iters = [], [], []
    for f, test, s_in, it in sorted(res, key=lambda r: r[0]):
        recs = []
        for i, s in test:
            oof[i] = s
            if qs[i].get("no_eval"):
                continue
            recs.append({**record(qs[i], s), "source": qs[i]["source"]})
        per_fold.append(summarize([r for r in recs if r["type"] != "no_answer"]))
        per_fold[-1]["varied"] = summarize([r for r in recs if r["source"] == "varied"])
        ins.append(s_in)
        iters.append(it)
    allrecs = [{**record(q, s), "source": q["source"]} for q, s in zip(qs, oof) if not q.get("no_eval")]
    tau = None  # no floor: the app always returns its best matches
    mf = metrics(allrecs, tau, 50)
    out = {"cfg": cfg, "k": k, "iters": iters,
           "macro_mean": float(np.mean([p["macro"] for p in per_fold])),
           "macro_std": float(np.std([p["macro"] for p in per_fold], ddof=1)),
           "train_macro": float(np.mean([p["macro"] for p in ins])),
           "per_type_mean": {t: float(np.mean([p["R@1"][t] for p in per_fold])) for t in ANSWERABLE},
           "per_type_std": {t: float(np.std([p["R@1"][t] for p in per_fold], ddof=1)) for t in ANSWERABLE},
           "per_type_train": {t: float(np.mean([p["R@1"][t] for p in ins])) for t in ANSWERABLE},
           "oof": {t: mf[t]["R@1"] for t in mf},
           "by_source": {}}
    out["gap"] = out["train_macro"] - out["macro_mean"]
    out["varied_mean"] = {t: float(np.mean([p["varied"]["R@1"][t] for p in per_fold])) for t in ANSWERABLE}
    out["varied_std"] = {t: float(np.std([p["varied"]["R@1"][t] for p in per_fold], ddof=1)) for t in ANSWERABLE}
    out["varied_macro_mean"] = float(np.mean([p["varied"]["macro"] for p in per_fold]))
    out["varied_macro_std"] = float(np.std([p["varied"]["macro"] for p in per_fold], ddof=1))
    out["varied_time_mean"] = float(np.mean([(p["varied"]["R@1"]["time_only"] + p["varied"]["R@1"]["order"]) / 2 for p in per_fold]))
    for src in ("fixed", "varied"):
        rs = [r for r in allrecs if r["source"] == src and r["type"] != "no_answer"]
        if rs:
            out["by_source"][src] = summarize(rs)
    out["n"] = {"questions": len(qs), "by_source": {s: sum(q["source"] == s for q in qs) for s in ("fixed", "varied")}}
    return out


def shap_report(qs: list[dict], cfg: dict, n_q: int = 600) -> dict:
    """Mean |SHAP| per feature, overall, per source (fixed vs varied wording) and per type, on held-out folds.
    A feature whose attribution lives almost only in one source or one phrasing is a template detector."""
    import shap

    drop = set(cfg.get("drop", []))
    keep = [i for i, n in enumerate(NAMES) if n not in drop]
    names = [NAMES[i] for i in keep]
    acc: dict = defaultdict(list)
    for f, (tr, te) in enumerate(folds(qs)):
        m = fit([qs[i] for i in tr], keep, cfg, seed=f)
        ex = shap.TreeExplainer(m.booster_)
        rng = np.random.default_rng(f)
        for i in rng.choice(te, min(n_q // 6, len(te)), replace=False):
            q = qs[i]
            if not len(q["X"]):
                continue
            sv = np.abs(np.asarray(ex.shap_values(q["X"][:, keep]))).mean(0)  # per question: mean over its candidates
            for key in ("all", q["source"], f"type:{q['type']}", f"{q['source']}:{q['type']}"):
                acc[key].append(sv)
    out = {k: dict(zip(names, np.mean(v, 0).round(4).tolist())) for k, v in acc.items()}
    if "fixed" in out and "varied" in out:
        out["ratio_fixed_over_varied"] = {n: round(out["fixed"][n] / max(out["varied"][n], 1e-6), 2) for n in names}
    return out


def boot_ci(hits: list[bool], n: int = 2000, seed: int = 0) -> tuple[float, float]:
    a = np.asarray(hits, dtype=float)
    if not len(a):
        return (float("nan"), float("nan"))
    b = np.random.default_rng(seed).choice(a, (n, len(a))).mean(1)
    return float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))


def dev_report(dev: list[dict], scores: list[np.ndarray], tau: float | None) -> dict:
    recs = [record(q, s) for q, s in zip(dev, scores)]
    out = {"metrics": metrics(recs, None, 50), "ci": {}}
    shown = lambda r: r["ids"]  # noqa: E731
    for t in ANSWERABLE:
        rs = [r for r in recs if r["type"] == t]
        h1 = [bool(shown(r)) and shown(r)[0] in r["expected"] for r in rs]
        h5 = [bool(set(shown(r)[:5]) & set(r["expected"])) for r in rs]
        out["ci"][t] = {"R@1": [float(np.mean(h1)), *boot_ci(h1)], "R@5": [float(np.mean(h5)), *boot_ci(h5)]}
    # time_only: in-window precision@10 and the chance baseline (a random entry from the true window)
    p10 = []
    for q, s in zip(dev, scores):
        if q["type"] != "time_only" or not q.get("range"):
            continue
        lo, hi = (datetime.fromisoformat(x).timestamp() * 1000 for x in q["range"])
        top = [q["cands"][j] for j in np.argsort(-s, kind="stable")[:10]]
        p10.append(np.mean([lo <= c.visit_time_ms < hi for c in top]) if top else 0.0)
    out["time_only"] = {"in_window_p@10": float(np.mean(p10)) if p10 else None, "p@10_ci": list(boot_ci(p10)),
                        "chance_R@1": 1.0,
                        "note": "labels accept every entry in the window, so a random in-window entry always hits"}
    return out, recs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["search", "final", "pools", "shap"])
    ap.add_argument("--ce", default="")
    ap.add_argument("--train", type=Path, nargs="+", default=DEFAULT_TRAIN)
    ap.add_argument("--only-source", choices=["fixed", "varied"], help="train/CV on one source only")
    ap.add_argument("--configs", type=Path, help="search: JSONL of configs")
    ap.add_argument("--config", default="{}", help="final: one config (JSON)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--dev", action="store_true", help="final: score dev once and log it")
    ap.add_argument("--dev-pools", type=Path, default=GEN / "dev")
    ap.add_argument("--pool", default="", help="k,D,M,E,D2,E2,HOSTS,PER_HOST (subset of the capture)")
    ap.add_argument("--write-to", type=Path, help="pools: write the --pool subset of each --train dir under this dir")
    ap.add_argument("--save", type=Path)
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    pool = tuple(int(x) for x in args.pool.split(",")) if args.pool else None
    if args.cmd == "pools":  # pool recall vs size for smaller (k, D, M); no model involved
        qs = [] if args.write_to else [q for r in args.train if (r / "pools.jsonl").exists() for q in read_pools(r)]
        qs = [q for q in qs if q["type"] != "no_answer"]
        if args.write_to:
            from breadcrumbs_ml.ltr.facts import Facts

            facts = Facts()
            for r in args.train:
                out = args.write_to / r.name
                out.mkdir(parents=True, exist_ok=True)
                with (out / "pools.jsonl").open("w") as f:
                    for line in (r / "pools.jsonl").read_text().splitlines():
                        q = json.loads(line)
                        from app.ports import RerankCandidate as RC

                        keep = subset({**q, "cands": [RC(**c) for c in q["cands"]]}, *(pool or POOL))
                        q["cands"] = [c for c, ok in zip(q["cands"], keep) if ok]
                        q["tags"] = {c["id"]: q["tags"][c["id"]] for c in q["cands"]} if q.get("tags") else None
                        facts.add(q)
                        f.write(json.dumps(q) + "\n")
                print("wrote", out)
            return
        import itertools

        rows = []
        grid = itertools.product((30, 50), (7, 10, 14), (3, 5), (2, 5), (60,), (1, 3), (8,), (5,), (0, 3, 5, 10), (0, 1, 3))
        for k, d, m, e, d2, e2, hosts, ph, mean, block in grid:
            hit, size = defaultdict(list), []
            for q in qs:
                keep = subset(q, k, d, m, e, d2, e2, hosts, ph, mean, block)
                exp = set(q.get("narrow_ids") or q["expected_ids"])  # narrow answers where the question has them
                tag = q["type"] + ("~v" if q.get("writer") == "qwen-varied" else "")
                hit[tag].append(any(c.id in exp for c, ok in zip(q["cands"], keep) if ok))
                size.append(keep.sum())
            rows.append({"pool": [k, d, m, e, d2, e2, hosts, ph, mean, block], "size": float(np.mean(size)),
                         "recall": float(np.mean(sum(hit.values(), []))), "min_type": float(min(np.mean(v) for v in hit.values())),
                         "per_type": {t: float(np.mean(v)) for t, v in hit.items()}})
        for r in sorted(rows, key=lambda r: r["size"]):
            print(f"{r['pool']} size {r['size']:6.1f} recall {r['recall']:.3f} min {r['min_type']:.3f} | "
                  + " ".join(f"{t[:5]} {v:.3f}" for t, v in sorted(r["per_type"].items())))
        if args.out:
            args.out.write_text(json.dumps(rows, indent=1))
        return
    qs = load_all(args.train, args.ce, pool=pool)
    if args.only_source:
        qs = [q for q in qs if q["source"] == args.only_source]
    print(f"{len(qs)} train questions: " + json.dumps({s: sum(q['source'] == s for q in qs) for s in ('fixed', 'varied')}), flush=True)
    if args.cmd == "search":
        cfgs = [json.loads(x) for x in args.configs.read_text().splitlines() if x.strip()]
        with args.out.open("a") as f:
            for cfg in cfgs:
                t0 = time.time()
                r = cv(qs, cfg, args.k)
                r["ce"], r["secs"] = args.ce, round(time.time() - t0)
                f.write(json.dumps(r) + "\n")
                f.flush()
                print(f"{json.dumps(cfg)}  CV macro {r['macro_mean']:.3f}±{r['macro_std']:.3f} train {r['train_macro']:.3f} "
                      f"gap {r['gap']:.3f} | " + " ".join(f"{t[:5]} {r['per_type_mean'][t]:.2f}" for t in ANSWERABLE)
                      + f" || VARIED macro {r['varied_macro_mean']:.3f}±{r['varied_macro_std']:.3f}: "
                      + " ".join(f"{t[:5]} {r['varied_mean'][t]:.2f}±{r['varied_std'][t]:.2f}" for t in ANSWERABLE)
                      + f" ({r['secs']}s)", flush=True)
        return
    cfg = json.loads(args.config)
    if args.cmd == "shap":
        rep = shap_report(qs, cfg)
        print(json.dumps(rep, indent=1))
        if args.out:
            args.out.write_text(json.dumps(rep, indent=1))
        return
    r = cv(qs, cfg, args.k)
    n_iter = int(np.median(r["iters"]))
    drop = set(cfg.get("drop", []))
    keep = [i for i, n in enumerate(NAMES) if n not in drop]
    m = fit(qs, keep, {**cfg, "n_iter": n_iter}, early=False)
    rep = {"label": args.label, "ce": args.ce, "cfg": cfg, "n_iter": n_iter, "cv": r, "featurizer": FEATURIZER}
    if args.dev:
        dev = load_all([args.dev_pools], args.ce, pool=pool)
        rep["dev"], recs = dev_report(dev, [predict(m, q["X"][:, keep]) for q in dev], None)
        log = Path("data/runs/dev_log.jsonl")
        with log.open("a") as f:
            f.write(json.dumps({"time": datetime.now(ZoneInfo("America/Chicago")).isoformat(), "label": args.label,
                                "ce": args.ce, "cfg": cfg, "dev": rep["dev"]["metrics"]}) + "\n")
        d = rep["dev"]["metrics"]
        print("DEV (no floor): " + " ".join(f"{t[:5]} {d[t]['R@1']:.3f}" for t in ANSWERABLE if t in d)
              + f" all {d['all_answerable']['R@1']:.3f}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, indent=1))
    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        m.booster_.save_model(str(args.save / "ltr.txt"))
        (args.save / "ltr.json").write_text(json.dumps({"features": [NAMES[k] for k in keep], "floor": None,
                                                        "mode": "train-cv", "objective": cfg.get("objective", "binary"),
                                                        "params": cfg, "n_iter": n_iter, "featurizer": FEATURIZER}, indent=1))
        print("saved", args.save)


if __name__ == "__main__":
    main()
