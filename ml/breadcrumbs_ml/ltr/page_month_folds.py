"""Leak-free (out-of-fold) cross-encoder scores for the LTR head's train pools.

The control cross-encoder trained on the train questions, so its train scores are overfit. This splits the
train questions into 2 folds by **history month and target page**, trains one control-recipe model per fold,
and scores each train pool with the model that never saw its fold.

Fold rule (decided once, before any score):
- A question's months are the calendar months (in its tz) of its expected entries; its pages are their page_id
  (url when there is none). Month folds: A = {06, 08}, B = {07, 09} (alternating, so both folds cover early and
  late history).
- "x" questions have expected entries in both month folds; they are assigned to the fold holding most of their
  expected entries (ties -> A) and flagged.
- A page is "cross" when it is an expected page of questions in both folds (x questions count for both).
  Questions with any cross page, and x questions, are purged: they train neither fold model. So no answer page
  and no month is in both models' training data, and every question is scored by the model of the other fold,
  which never saw its page (and, except for x questions, never saw its month).
- No-answer questions (train_na) have no expected entries: fold by the month of `now`; they train neither model.

usage:
  uv run python -m breadcrumbs_ml.ltr.page_month_folds split [--out data/ltr/cf2]
      -> <out>/folds.json, <out>/{a,b}/train.parquet (fold CE training groups),
         <out>/score_{a,b}_<split>/pools.jsonl (the pools each fold model must score)
  uv run python -m breadcrumbs_ml.ltr.page_month_folds merge --pools data/ltr/train --name <cache name>
      -> <pools>/scores/<name>.npy assembled from the two fold models' scores
"""

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

FOLD_MONTHS = {"06": "a", "08": "a", "07": "b", "09": "b"}
OTHER = {"a": "b", "b": "a"}
MIX = Path("data/train/mix-synth-snowflake-ft-first-stage-snowflake/train.parquet")


def month_fold(ms: int, tz: str) -> str:
    m = datetime.fromtimestamp(ms / 1000, ZoneInfo(tz)).strftime("%m")
    if m not in FOLD_MONTHS:
        raise ValueError(f"history month {m} has no fold")
    return FOLD_MONTHS[m]


def assign(questions: list[dict], entries: dict[str, tuple[str, int]]) -> dict[str, dict]:
    """question id -> {fold, months, x, purged, pages}. entries: id -> (page key, visit_time_ms)."""
    out: dict[str, dict] = {}
    page_folds: dict[str, set] = {}
    for q in questions:
        tz = q.get("tz", "America/Chicago")
        if not q["expected_ids"]:
            m = datetime.fromisoformat(q["now"]).astimezone(ZoneInfo(tz)).strftime("%m")
            out[q["id"]] = {"fold": FOLD_MONTHS.get(m, "a"), "x": False, "purged": True, "pages": [], "no_answer": True}
            continue
        folds = Counter(month_fold(entries[i][1], tz) for i in q["expected_ids"])
        pages = sorted({entries[i][0] for i in q["expected_ids"]})
        fold = "a" if folds["a"] >= folds["b"] else "b"
        out[q["id"]] = {"fold": fold, "x": len(folds) > 1, "purged": False, "pages": pages, "no_answer": False}
        for p in pages:
            page_folds.setdefault(p, set()).update(folds)
    cross = {p for p, f in page_folds.items() if len(f) > 1}
    for r in out.values():
        if not r["no_answer"]:
            r["purged"] = r["x"] or any(p in cross for p in r["pages"])
    return out


def load_entries(db: Path) -> dict[str, tuple[str, int]]:
    con = sqlite3.connect(db)
    return {i: (pid or url, int(t)) for i, pid, url, t in con.execute("select id, page_id, url, visit_time_ms from entries")}


def cmd_split(args) -> None:
    import pandas as pd

    from breadcrumbs_ml.ltr.data import read_pools

    qs = [json.loads(line) for line in args.questions.read_text().splitlines()]
    folds = assign(qs, load_entries(args.db))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "folds.json").write_text(json.dumps(folds))
    mix = pd.read_parquet(MIX)
    for f in "ab":
        keep = {qid for qid, r in folds.items() if r["fold"] == f and not r["purged"]}
        part = mix[mix.group.isin(keep)]
        (args.out / f).mkdir(exist_ok=True)
        part.to_parquet(args.out / f / "train.parquet")
        print(f"fold {f}: {part.group.nunique()} CE training groups")
    # sanity: the two folds' CE training data share no answer page and no history month
    pages = {f: {p for r in folds.values() if r["fold"] == f and not r["purged"] for p in r["pages"]} for f in "ab"}
    assert not pages["a"] & pages["b"]
    c = Counter((r["fold"], "no_answer" if r["no_answer"] else "x" if r["x"] else "purged" if r["purged"] else "clean")
                for r in folds.values())
    print("questions by (fold, class):", dict(sorted(c.items())))
    for split in args.pools:
        pools = read_pools(split)
        for f in "ab":  # model f scores the questions of the other fold
            d = args.out / f"score_{f}_{split.name}"
            d.mkdir(exist_ok=True)
            lines = [line for line, q in zip((split / "pools.jsonl").read_text().splitlines(), pools)
                     if folds[q["id"]]["fold"] == OTHER[f]]
            (d / "pools.jsonl").write_text("\n".join(lines) + "\n")
            print(f"{d}: {len(lines)} questions")


def cmd_merge(args) -> None:
    from breadcrumbs_ml.ltr.data import read_pools

    folds = json.loads((args.cf / "folds.json").read_text())
    pools = read_pools(args.pools)
    part = {f: iter(np.load(args.cf / f"score_{f}_{args.pools.name}" / "scores" / f"{args.model_prefix}{f}.npy"))
            for f in "ab"}
    out = []
    for q in pools:
        scorer = OTHER[folds[q["id"]]["fold"]]
        out.extend(next(part[scorer]) for _ in q["cands"])
    for f in "ab":
        assert next(part[f], None) is None, f"fold model {f} has leftover scores"
    (args.pools / "scores").mkdir(exist_ok=True)
    np.save(args.pools / "scores" / f"{args.name}.npy", np.asarray(out, dtype=np.float32))
    print(f"wrote {len(out)} out-of-fold scores to {args.pools}/scores/{args.name}.npy")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("split")
    s.add_argument("--questions", type=Path, default=Path("data/questions/synth/train.jsonl"))
    s.add_argument("--db", type=Path, default=Path("data/private/synth/history.db"))
    s.add_argument("--pools", type=Path, nargs="*", default=[Path("data/ltr/train"), Path("data/ltr/train_na")])
    s.add_argument("--out", type=Path, default=Path("data/ltr/cf2"))
    m = sub.add_parser("merge")
    m.add_argument("--cf", type=Path, default=Path("data/ltr/cf2"))
    m.add_argument("--pools", type=Path, required=True)
    m.add_argument("--model-prefix", default="gte-reranker-modernbert-base-none-mix-synth-cf")
    m.add_argument("--name", default="gte-reranker-modernbert-base-none-mix-synth-oof")
    args = ap.parse_args()
    {"split": cmd_split, "merge": cmd_merge}[args.cmd](args)


if __name__ == "__main__":
    main()
