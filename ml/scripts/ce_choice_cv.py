"""Which cross-encoder feeds the final LightGBM head: the same grouped CV on the same varied-wording questions,
the same pool and the same head settings, only the CE scores differ.

Questions: the September varied-wording fold (data/ltr/vsep2: ltr-train-data's Qwen questions, narrow labels),
pooled by the app's own executor pool (ltr-resolver's generic pool). Every CE score there is out of fold:
CE run 2 never saw September questions or their pages; the cross-fit CE (`ltrtd-cf`) scores each question with
the fold model that did not train on it (merged here from data/ltr/cfv/f{0,1}).
Folds: GroupKFold over answer groups (min answer key), then training questions sharing an answer key with the
held-out fold are purged (ltr.cv.answer_keys). Head: ltr-train-data's CV-chosen settings, early stopping on an
inner grouped set (ltr.cv.fit).

usage: uv run --group train python ml/scripts/ce_choice_cv.py --ce gte-reranker-modernbert-base-text-v3-varied-r2 ltrtd-cf \
          --cfg data/runs/final_cfg.json --out data/results/ce_choice_cv.json
"""

import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.model_selection import GroupKFold

from breadcrumbs_ml.eval.app_eval import bootstrap_ci
from breadcrumbs_ml.ltr import cv as C
from breadcrumbs_ml.ltr.data import read_pools
from breadcrumbs_ml.ltr.train import record

TYPES = C.ANSWERABLE


def merge_cf(pools: Path, parts: list[Path], models: list[str], name: str) -> None:
    """Out-of-fold scores in pools order; questions no fold held out (no_answer) get NaN and are not evaluated."""
    got = {}
    for d, m in zip(parts, models):
        s = np.load(d / "scores" / f"{m}.npy")
        i = 0
        for q in read_pools(d):
            got[q["id"]] = s[i : i + len(q["cands"])]
            i += len(q["cands"])
    out = []
    for q in read_pools(pools):
        out.append(got.get(q["id"], np.full(len(q["cands"]), np.nan, dtype=np.float32)))
        assert q["id"] in got or q["type"] == "no_answer", q["id"]
    (pools / "scores").mkdir(exist_ok=True)
    np.save(pools / "scores" / f"{name}.npy", np.concatenate(out).astype(np.float32))


def folds(qs: list[dict], k: int) -> list[tuple[np.ndarray, np.ndarray]]:
    groups = [min(q["keys"]) if q["keys"] else q["id"] for q in qs]
    out = []
    for tr, te in GroupKFold(n_splits=k).split(np.zeros(len(qs)), groups=groups):
        held = set().union(*(qs[i]["keys"] for i in te))
        out.append((np.array([i for i in tr if not (qs[i]["keys"] & held)]), te))
    return out


def run(qs: list[dict], cfg: dict, k: int) -> dict:
    drop = set(cfg.get("drop", []))
    keep = [i for i, n in enumerate(C.NAMES) if n not in drop]
    per_fold, recs, iters = [], [], []
    for f, (tr, te) in enumerate(folds(qs, k)):
        m = C.fit([qs[i] for i in tr], keep, cfg, seed=f)
        iters.append(int(m.best_iteration_ or m.n_estimators))
        rs = [record(qs[i], C.predict(m, qs[i]["X"][:, keep])) for i in te]
        recs += rs
        per_fold.append({t: np.mean([r["ids"][:1] and r["ids"][0] in r["expected"] for r in rs if r["type"] == t] or [np.nan])
                         for t in TYPES})
    out = {"n": {t: sum(r["type"] == t for r in recs) for t in TYPES}, "R@1": {}, "R@1_fold_std": {}, "R@1_ci": {}, "R@5": {}}
    for t in TYPES + ["all"]:
        rs = [r for r in recs if t == "all" or r["type"] == t]
        h1 = [bool(r["ids"]) and r["ids"][0] in r["expected"] for r in rs]
        out["R@1"][t] = round(float(np.mean(h1)), 4)
        out["R@1_ci"][t] = bootstrap_ci(h1)
        out["R@5"][t] = round(float(np.mean([bool(set(r["ids"][:5]) & set(r["expected"])) for r in rs])), 4)
        if t != "all":
            out["R@1_fold_std"][t] = round(float(np.nanstd([p[t] for p in per_fold], ddof=1)), 4)
    out["time_order_mean"] = round((out["R@1"]["time_only"] + out["R@1"]["order"]) / 2, 4)
    out["iters"] = iters
    return out


POOL = {"rerank_k": 100, "rerank_recent": 20, "rerank_cover_days": 8, "rerank_cover_per_day": 30,
        "rerank_cover_far_days": 60, "rerank_cover_far_per_day": 2, "rerank_host_top": 10, "rerank_host_per": 3}


def save(qs: list[dict], cfg: dict, n_iter: int, serve_ce: str, out: Path, info: dict) -> None:
    """Train once on every question with the CV-chosen settings (no early stopping: n_iter = mean CV best)."""
    drop = set(cfg.get("drop", []))
    keep = [i for i, n in enumerate(C.NAMES) if n not in drop]
    m = C.fit(qs, keep, {**cfg, "n_iter": n_iter}, seed=0, early=False)
    out.mkdir(parents=True, exist_ok=True)
    m.booster_.save_model(str(out / "ltr.txt"))
    (out / "ltr.json").write_text(json.dumps({"features": [C.NAMES[i] for i in keep], "floor": None, "params": cfg,
                                              "n_iter": n_iter, **info}, indent=1) + "\n")
    (out / "reranker.json").write_text(json.dumps({"version": out.name, "features": "ltr", "cross_encoder": serve_ce,
                                                   "pool": POOL}, indent=1) + "\n")
    print("saved", out, "n_iter", n_iter, "questions", len(qs))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pools", type=Path, default=Path("data/ltr/vsep2"))
    ap.add_argument("--ce", nargs="+", required=True)
    ap.add_argument("--cfg", type=Path, required=True)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--merge-cf", action="store_true", help="first build <pools>/scores/ltrtd-cf.npy from data/ltr/cfv")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--save", type=Path, help="train once with the better CE (time_only + order mean) and export here")
    ap.add_argument("--serve-ce", nargs="*", default=[], help="CE=PATH: the model that scores at serving time for each CE name")
    args = ap.parse_args()
    if args.merge_cf:
        merge_cf(args.pools, [Path("data/ltr/cfv/f0") / args.pools.name, Path("data/ltr/cfv/f1") / args.pools.name],
                 ["ltrtd-ce-f0", "ltrtd-ce-f1"], "ltrtd-cf")
    cfg = json.loads(args.cfg.read_text())
    res = {"cfg": cfg, "pools": str(args.pools), "k": args.k}
    for ce in args.ce:
        qs = C.load_all([args.pools], ce)
        res[ce] = run(qs, cfg, args.k)
        print(ce, json.dumps({"R@1": res[ce]["R@1"], "time_order": res[ce]["time_order_mean"]}), flush=True)
    if args.save:
        best = max(args.ce, key=lambda c: (res[c]["time_order_mean"], res[c]["R@1"]["all"]))
        res["chosen"] = best
        serve = dict(x.split("=", 1) for x in args.serve_ce).get(best, f"ml/models/reranker/{best}")
        save(C.load_all([args.pools], best), cfg, int(round(np.mean(res[best]["iters"]))), serve, args.save,
             {"ce_scores": best, "trained_on": str(args.pools), "chosen_by": "varied-fold CV, time_only+order R@1 mean"})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=1) + "\n")


if __name__ == "__main__":
    main()
