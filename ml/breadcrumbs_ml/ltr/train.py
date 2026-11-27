"""Train the LTR head (LightGBM lambdarank) on cached pools and cross-encoder scores; score it on dev.

Groups are questions; label 1 for an expected entry, 0 otherwise. Groups without a positive in the
pool (no-answer questions, pool misses) carry no lambdarank gradient and are skipped in training.
Dev metrics use app_eval.metrics, with the no-answer floor tuned on the LTR score.

usage: uv run python -m breadcrumbs_ml.ltr.train --ce gte-reranker-modernbert-base-none-mix-synth-v1 \
          [--mode train|devcv|train+devcv] [--drop ce,ce_rank] [--save ml/models/reranker/<new>]
"""

import argparse
import json
from pathlib import Path

import warnings

import lightgbm as lgb
import numpy as np

from breadcrumbs_ml.eval.app_eval import metrics
from breadcrumbs_ml.ltr.data import read_pools
from breadcrumbs_ml.ltr.features import NAMES, featurize

MONOTONE: dict[str, int] = {}
from datetime import datetime

warnings.filterwarnings("ignore", message="X does not have valid feature names")

PARAMS = dict(objective="lambdarank", n_estimators=300, learning_rate=0.05, num_leaves=15, min_child_samples=20,
              subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, lambdarank_truncation_level=10,
              verbose=-1)


def load(root: Path, ce: str) -> list[dict]:
    pools = read_pools(root)
    n_all = sum(len(q["cands"]) for q in pools)
    scores = np.zeros(n_all, dtype=np.float32) if ce == "zero" else np.load(root / "scores" / f"{ce}.npy")
    i = 0
    for q in pools:
        n = len(q["cands"])
        q["ce"] = scores[i : i + n].astype(float)
        i += n
        now = datetime.fromisoformat(q["now"])
        q["X"] = featurize(q["question"], q["cands"], list(q["ce"]), now, q["tz"])
        exp = set(q["expected_ids"])
        narrow = set(q.get("narrow_ids") or [])
        # graded: 2 = the narrow answer(s) (e.g. the part of the day asked for), 1 = elsewhere in the window
        q["y"] = np.array([2 if c.id in narrow else int(c.id in exp) for c in q["cands"]])
        if LABELS["mode"] == "top" and q["y"].any():
            q["y"] = (q["y"] == q["y"].max()).astype(int)
        if narrow:  # strict evaluation, as in the stress set: only the narrow answers count
            q["expected_ids"] = sorted(narrow)
    assert i == len(scores), (i, len(scores))
    return pools


class Head:
    """A fitted LightGBM model with one predict(X) -> final score, whatever the objective."""

    def __init__(self, model, binary: bool) -> None:
        self.model, self.binary = model, binary
        self.booster_ = model.booster_

    def predict(self, X):
        return self.booster_.predict(X, raw_score=True)  # raw margin for binary: monotone in the probability


EXTRA_MONO: dict[str, int] = {}
LABELS = {"mode": "graded"}


def fit(qs: list[dict], keep: list[int], params: dict, seed: int = 0) -> Head:
    """lambdarank / rank_xendcg: groups with a positive only. binary: every group, including no-answer
    questions (all negatives), so the score has an absolute meaning the no-answer floor can use."""
    binary = params.get("objective") == "binary"
    qs = [q for q in qs if len(q["y"]) and (binary or q["y"].any())]
    X = np.vstack([q["X"][:, keep] for q in qs])
    if binary:  # positives = the group's top grade (the narrow answers when there are any)
        y = np.concatenate([(q["y"] == q["y"].max()).astype(int) if q["y"].any() else q["y"] for q in qs])
    else:
        y = np.concatenate([q["y"] for q in qs])
    names = [NAMES[k] for k in keep]
    mono = [EXTRA_MONO.get(n, MONOTONE.get(n, 0)) for n in names]
    if binary:
        p = {k: v for k, v in params.items() if not k.startswith("lambdarank")}
        m = lgb.LGBMClassifier(**p, random_state=seed, monotone_constraints=mono)
        m.fit(X, y, feature_name=names)
    else:
        m = lgb.LGBMRanker(**params, random_state=seed, monotone_constraints=mono)
        m.fit(X, y, group=[len(q["y"]) for q in qs], feature_name=names)
    return Head(m, binary)


def answer_groups(qs: list[dict]) -> np.ndarray:
    """CV groups: questions joined (union-find) when they share an expected entry, so folds share no answers.
    No-answer questions are their own groups."""
    parent = list(range(len(qs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, q in enumerate(qs):
        for e in q["expected_ids"]:
            if e in owner:
                parent[find(i)] = find(owner[e])
            else:
                owner[e] = i
    return np.array([find(i) for i in range(len(qs))])


def cv_scores(qs: list[dict], keep: list[int], params: dict, folds: int, seed: int = 0) -> list[np.ndarray]:
    """Out-of-fold scores from a GroupKFold over answer groups."""
    from sklearn.model_selection import GroupKFold

    g = answer_groups(qs)
    out: list = [None] * len(qs)
    fold_of = np.zeros(len(qs), dtype=int)
    for f, (tr, te) in enumerate(GroupKFold(n_splits=folds).split(np.zeros(len(qs)), groups=g)):
        model = fit([qs[i] for i in tr], keep, params, seed=seed + f)
        for i in te:
            out[i] = model.predict(qs[i]["X"][:, keep]) if len(qs[i]["X"]) else np.zeros(0)
            fold_of[i] = f
    return out, fold_of


def record(q: dict, s: np.ndarray, ms: float = 0.0) -> dict:
    order = np.argsort(-s, kind="stable")
    cands = q["cands"]
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(q["tz"])
    exp = set(q["expected_ids"])
    fs = np.array([c.first_stage_score if c.first_stage_score is not None else -1 for c in cands])
    fs_order = np.argsort(-fs, kind="stable")
    fs_rank = next((i for i, j in enumerate(fs_order) if cands[j].id in exp), None)
    top = [cands[j] for j in order[:10]]
    return {"id": q["id"], "type": q["type"], "expected": sorted(exp), "ids": [c.id for c in top],
            "times": [datetime.fromtimestamp(c.visit_time_ms / 1000, zone).isoformat() for c in top],
            "top_score": float(s[order[0]]) if len(s) else None, "range": q["range"],
            "fs_rank": fs_rank, "in_pool": any(c.id in exp for c in cands), "ms": ms}


def tune_floor(recs: list[dict], min_na: float) -> float | None:
    """The floor that keeps most answerable top-1 hits while the no-answer 'not found' rate stays >= min_na."""
    na = sorted(r["top_score"] for r in recs if r["type"] == "no_answer")
    if not na:
        return None
    best, best_hits = None, -1
    for t in sorted({r["top_score"] for r in recs} | {na[-1] + 1e-6}):
        if np.mean([s < t for s in na]) < min_na:
            continue
        hits = sum(r["top_score"] >= t and r["ids"][0] in r["expected"] for r in recs if r["type"] != "no_answer" and r["ids"])
        if hits > best_hits:
            best, best_hits = t, hits
    return float(best)


def evaluate(dev: list[dict], scores: list[np.ndarray], min_na: float, k: int = 50) -> tuple[dict, float | None, list]:
    recs = [record(q, s) for q, s in zip(dev, scores)]
    tau = tune_floor(recs, min_na)
    return metrics(recs, tau, k), tau, recs


def table(m: dict) -> str:
    rows = []
    for t in ["topic", "topic_time", "kind", "site", "frequency", "order", "time_only", "vague", "all_answerable", "no_answer"]:
        if t in m:
            v = m[t]
            rows.append(f"{t:15s} " + (f"na={v['no_answer_rate']:.3f}" if t == "no_answer" else
                                       f"R@1={v['R@1']:.3f} R@5={v['R@5']:.3f} pool={v['pool_recall']:.3f}"))
    return "\n".join(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--train", type=Path, nargs="+", default=[Path("data/ltr/train"), Path("data/ltr/train_na")])
    ap.add_argument("--dev", type=Path, default=Path("data/ltr/dev"))
    ap.add_argument("--ce", required=True)
    ap.add_argument("--ce-train", help="score cache for the train pools if different (e.g. cross-fitted scores); "
                    "dev and serving always use --ce")
    ap.add_argument("--mode", default="train", choices=["train", "devcv", "train+devcv", "ce-only", "cv"],
                    help="cv: grouped CV on --train only (dev is not read); floor tuned on out-of-fold train scores")
    ap.add_argument("--drop", default="")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--dev-weight", type=int, default=1, help="repeat dev groups this many times in train+devcv")
    ap.add_argument("--min-na", type=float, default=0.9)
    ap.add_argument("--no-floor", action="store_true", help="owner decision 23:40: no 'not found'; drop no-answer "
                    "questions and report with no cutoff")
    ap.add_argument("--objective", default="lambdarank", choices=["lambdarank", "binary", "rank_xendcg"])
    ap.add_argument("--params", default="{}", help="JSON overrides of the LightGBM params")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--labels", default="graded", choices=["graded", "top"],
                    help="graded: narrow answers 2, rest of the window 1; top: only the top grade is relevant")
    ap.add_argument("--monotone", default="", help="extra constraints, e.g. ce:1,ce_z:1,ce_gap:1")
    ap.add_argument("--save", type=Path, help="fit on everything the mode uses and save the head here")
    ap.add_argument("--out", type=Path, help="write metrics + records JSON")
    args = ap.parse_args()
    params = {**PARAMS, "objective": args.objective, **json.loads(args.params)}
    drop = {d for d in args.drop.split(",") if d}
    EXTRA_MONO.update({k: int(v) for k, v in (x.split(":") for x in args.monotone.split(",") if x)})
    keep = [i for i, n in enumerate(NAMES) if n not in drop]
    LABELS["mode"] = args.labels
    train = [q for t in args.train if (t / "pools.jsonl").exists() for q in load(t, args.ce_train or args.ce)] if args.mode in ("train", "train+devcv", "cv") else []
    if args.no_floor:
        train = [q for q in train if q["type"] != "no_answer"]
    if args.mode == "cv":
        oof, fold_of = cv_scores(train, keep, params, args.folds, args.seed)
        recs = [record(q, s) for q, s in zip(train, oof)]
        tau = None if args.no_floor else tune_floor(recs, args.min_na)
        per_fold = [metrics([r for r, f in zip(recs, fold_of) if f == k], tau, 50) for k in range(args.folds)]
        pooled = metrics(recs, tau, 50)
        print(f"train grouped CV ({args.folds} folds, {len(set(answer_groups(train)))} answer groups), floor={tau}")
        types = [t for t in pooled if t != "no_answer"]
        for t in types + ([] if args.no_floor else ["no_answer"]):
            k = "no_answer_rate" if t == "no_answer" else "R@1"
            vals = [m[t][k] for m in per_fold if t in m]
            extra = "" if t == "no_answer" else f" R@5={pooled[t]['R@5']:.3f} pool={pooled[t]['pool_recall']:.3f}"
            if t in pooled:
                print(f"  {t:15s} {k}={pooled[t][k]:.3f} (folds {np.mean(vals):.3f}±{np.std(vals):.3f}){extra}")
        nofl = metrics(recs, None, 50)
        print("  no floor R@1: " + " ".join(f"{t}={nofl[t]['R@1']:.3f}" for t in types))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps({"mode": "cv", "ce": args.ce, "params": params, "drop": sorted(drop), "floor": tau,
                                            "pooled": pooled, "folds": per_fold, "no_floor": nofl, "records": recs}, indent=1))
        if args.save:
            model = fit(train, keep, params, seed=args.seed)
            args.save.mkdir(parents=True, exist_ok=True)
            model.booster_.save_model(str(args.save / "ltr.txt"))
            (args.save / "ltr.json").write_text(json.dumps({"features": [NAMES[k] for k in keep], "floor": tau,
                                                            "floor_from": "train grouped-CV out-of-fold scores",
                                                            "mode": "cv", "params": params}, indent=1))
        return
    dev = load(args.dev, args.ce)
    if args.no_floor:
        dev = [q for q in dev if q["type"] != "no_answer"]

    if args.mode == "ce-only":
        scores = [q["ce"] for q in dev]
        model = None
    elif args.mode == "train":
        model = fit(train, keep, params, seed=args.seed)
        scores = [model.predict(q["X"][:, keep]) if len(q["X"]) else np.zeros(0) for q in dev]
        tr = [record(q, model.predict(q["X"][:, keep])) for q in train]
        print("train (in-sample)\n" + table(metrics(tr, None, 50)))
    else:  # cross-fit on dev: each fold is scored by a head that never saw it
        rng = np.random.default_rng(0)
        fold = rng.permutation(len(dev)) % args.folds
        scores = [None] * len(dev)
        for f in range(args.folds):
            fit_on = train + [q for q, g in zip(dev, fold) if g != f] * args.dev_weight
            model = fit(fit_on, keep, params, seed=f)
            for i, (q, g) in enumerate(zip(dev, fold)):
                if g == f:
                    scores[i] = model.predict(q["X"][:, keep]) if len(q["X"]) else np.zeros(0)
        model = fit(train + dev * args.dev_weight, keep, params) if args.save else None

    m, tau, recs = evaluate(dev, scores, args.min_na)
    if args.no_floor:
        tau, m = None, metrics(recs, None, 50)
    print(f"dev ({args.mode}, ce={args.ce}, no floor)\n" + table(metrics(recs, None, 50)))
    print(f"dev ({args.mode}, ce={args.ce}, floor={tau})\n" + table(m))
    if model is not None:
        imp = model.booster_.feature_importance("gain")
        tot = imp.sum() or 1.0
        top = sorted(zip(model.booster_.feature_name(), imp / tot), key=lambda x: -x[1])
        print("gain share: " + ", ".join(f"{n} {v:.3f}" for n, v in top[:15]))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"mode": args.mode, "ce": args.ce, "objective": args.objective, "drop": sorted(drop), "params": params,
                                        "floor": tau, "metrics": m, "records": recs}, indent=1))
    if args.save and model is not None:
        args.save.mkdir(parents=True, exist_ok=True)
        model.booster_.save_model(str(args.save / "ltr.txt"))
        (args.save / "ltr.json").write_text(json.dumps({"features": [NAMES[k] for k in keep], "floor": tau,
                                                        "mode": args.mode, "params": params}, indent=1))


if __name__ == "__main__":
    main()
