"""LightGBM lambdarank head: grouped CV on a pools set with out-of-fold CE scores, then export.

Two configs, fixed in advance: the CV-chosen settings (ml/scripts/head_config.json) and the same without the
relative CE features (ce_rank, ce_z, ce_gap). The better on all-answerable R@1 (then R@10) is trained on every
question and exported. With --baseline, the previous head is scored on the questions both sets share.

usage: uv run --group train python ml/scripts/train_head.py --pools data/ltr/v5/vsep --ce v5-cf --tag v5 \\
          --export ml/models/reranker/ltr-v5 --serve-ce ml/models/reranker/ltrv5-ce-full --out data/results/head_cv_v5.json \\
          [--baseline data/ltr/vsep2:ltrtd-cf]
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import ce_choice_cv as X  # noqa: E402

from breadcrumbs_ml.eval.app_eval import bootstrap_ci  # noqa: E402
from breadcrumbs_ml.ltr import cv as C  # noqa: E402
from breadcrumbs_ml.ltr.train import record  # noqa: E402

TYPES = C.ANSWERABLE


def run(qs: list[dict], cfg: dict, k: int = 5) -> tuple[list[dict], list[int]]:
    keep = [i for i, n in enumerate(C.NAMES) if n not in set(cfg.get("drop", []))]
    recs, iters = [], []
    for f, (tr, te) in enumerate(X.folds(qs, k)):
        m = C.fit([qs[i] for i in tr], keep, cfg, seed=f)
        iters.append(int(m.best_iteration_ or m.n_estimators))
        recs += [record(qs[i], C.predict(m, qs[i]["X"][:, keep])) for i in te]
    return recs, iters


def table(recs: list[dict], ids: set | None = None) -> dict:
    rs = [r for r in recs if ids is None or r["id"] in ids]
    out = {}
    for t in TYPES + ["all"]:
        x = [r for r in rs if t == "all" or r["type"] == t]
        if x:
            h = {n: [bool(set(r["ids"][:n]) & set(r["expected"])) for r in x] for n in (1, 5, 10)}
            out[t] = {"n": len(x), "R@1": round(float(np.mean(h[1])), 3), "R@1_ci": bootstrap_ci(h[1]),
                      "R@5": round(float(np.mean(h[5])), 3), "R@10": round(float(np.mean(h[10])), 3)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pools", type=Path, required=True)
    ap.add_argument("--ce", required=True, help="CE score name in <pools>/scores/")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--cfg", type=Path, default=Path(__file__).parent / "head_config.json")
    ap.add_argument("--export", type=Path)
    ap.add_argument("--serve-ce", help="the CE the exported head runs with at serving time")
    ap.add_argument("--baseline", help="POOLS_DIR:CE of the previous head, scored on the shared questions")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    cfg = json.loads(a.cfg.read_text())
    configs = {a.tag: cfg, a.tag + "_no_rel": {**cfg, "drop": cfg["drop"] + ["ce_rank", "ce_z", "ce_gap"]}}
    new = C.load_all([a.pools], a.ce)
    shared = None
    res: dict = {"n": len(new)}
    if a.baseline:
        bp, bce = a.baseline.split(":")
        old = C.load_all([Path(bp)], bce)
        shared = {q["id"] for q in old} & {q["id"] for q in new}
        res["baseline"] = table(run(old, cfg)[0], shared)
    for name, c in configs.items():
        recs, it = run(new, c)
        res[name] = {"all": table(recs), "shared": table(recs, shared) if shared else None, "iters": it}
    for name in (["baseline"] if a.baseline else []) + list(configs):
        t = res[name] if name == "baseline" else (res[name]["shared"] or res[name]["all"])
        print(f"{name:12s} " + " ".join(f"{k[:5]} {v['R@1']:.2f}/{v['R@10']:.2f}" for k, v in t.items()))
    best = max(configs, key=lambda n: (res[n]["all"]["all"]["R@1"], res[n]["all"]["all"]["R@10"]))
    res["chosen"] = best
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(res, indent=1) + "\n")
    if a.export:
        X.save(new, configs[best], int(round(np.mean(res[best]["iters"]))), a.serve_ce, a.export,
               {"ce_scores": a.ce, "trained_on": str(a.pools), "chosen_by": f"grouped CV: {best}"})
        print("exported", a.export, "config", best)


if __name__ == "__main__":
    main()
