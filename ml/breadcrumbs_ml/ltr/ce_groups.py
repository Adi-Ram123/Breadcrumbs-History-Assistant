"""Cross-encoder training groups from the generic pools (the exact serving distribution), with hard negatives.

One group per answerable question whose answer is in the pool: the positive (a narrow answer when the question has
one, else an expected entry), then up to 8 negatives, hardest first:
  - real pool entries with graded label 1 (the same page at another time; inside the window but not expected),
    and for narrow questions the non-narrow window entries;
  - numeric copies of the positive, only for questions where time or count decides the answer (time_only,
    topic_time, order, frequency): shifted by hours or days, or with fewer visits; their order facts
    recomputed from the history;
  - same-day entries at other times, same-site entries, then first-stage look-alikes.
Questions are restricted to `--ids` (a fold) so cross-fitted models never see the questions they score.

usage: uv run python -m breadcrumbs_ml.ltr.ce_groups --pools data/ltr/gen/train data/ltr/gen/varied \
          [--fold 0 --k 2] --out data/train/ltrtd-fold0
"""

import argparse
import random
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from breadcrumbs_ml.ltr.facts import Facts, _site

HOUR, DAY = 3600_000, 86400_000
NUMERIC = {"time_only", "topic_time", "order", "frequency"}


def build(q: dict, rng: random.Random, facts: Facts, n_neg: int = 8) -> list[dict]:
    from breadcrumbs_ml.ltr.cv import graded

    cands = q["cands"]
    g = graded({**q, "expected_ids": q.get("window_ids") or q["expected_ids"]})
    top = 3 if (g == 3).any() else 2
    pos_idx = [i for i in range(len(cands)) if g[i] == top]
    if not pos_idx:
        return []
    p = cands[rng.choice(pos_idx)]
    zone = ZoneInfo(q["tz"])
    now_ms = int(datetime.fromisoformat(q["now"]).timestamp() * 1000)
    negs, seen = [], {p.id}

    def take(c):
        if c.id not in seen and len(negs) < n_neg:
            seen.add(c.id)
            negs.append(asdict(c))

    hard = [c for c, y in zip(cands, g) if y == 1 or (top == 3 and y == 2)]
    for c in rng.sample(hard, min(3, len(hard))):
        take(c)
    if q["type"] in NUMERIC:
        lo = hi = None
        if q.get("range"):
            lo, hi = (int(datetime.fromisoformat(x).timestamp() * 1000) for x in q["range"])
        for k in range(12):
            if len(negs) >= 6:
                break
            c = asdict(p)
            if q["type"] == "frequency" and k % 2 == 0:
                c["visit_count"] = rng.randint(1, max(1, min(3, p.visit_count - 1)))
                if c["visit_count"] >= p.visit_count:
                    continue
            else:
                sign = 1 if (q["type"] == "order" and q.get("range")) else -1 if q["type"] == "order" else rng.choice([-1, 1])
                shift = rng.choice([rng.randint(1, 10) * DAY, rng.randint(2, 14) * HOUR]) * sign
                c["visit_time_ms"] = p.visit_time_ms + shift
                if c["visit_time_ms"] > now_ms:
                    continue
                if q["type"] in ("time_only", "topic_time") and lo is not None and lo <= c["visit_time_ms"] < hi \
                        and not q.get("narrow_ids"):
                    continue  # still inside the range: not a wrong answer
                c["day_rank"], c["latest_on_site"], c["day_left"], c["part_rank"], c["part_left"] = facts.of(c, now_ms, zone)
                c.update(facts.asked(c, q.get("intent"), now_ms))
            c["id"] = f"{p.id}~{k}"
            seen.add(c["id"])
            negs.append(c)
    pday = datetime.fromtimestamp(p.visit_time_ms / 1000, zone).date()
    same_day = [c for c in cands if datetime.fromtimestamp(c.visit_time_ms / 1000, zone).date() == pday]
    same_site = [c for c in cands if _site(c.url) == _site(p.url)]
    for c in rng.sample(same_day, min(2, len(same_day))) + rng.sample(same_site, min(2, len(same_site))):
        if g[cands.index(c)] == 0:
            take(c)
    fs = sorted((c for c, y in zip(cands, g) if y == 0), key=lambda c: -(c.first_stage_score or -1))
    for c in fs[:20]:
        take(c)
    base = {"group": q["id"], "question": q["question"], "now": q["now"], "tz": q["tz"]}
    return [{**base, **asdict(p), "label": 1}] + [{**base, **c, "label": 0} for c in negs]


def main() -> None:
    from breadcrumbs_ml.ltr.cv import answer_keys, folds, id_pages
    from breadcrumbs_ml.ltr.data import read_pools

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pools", type=Path, nargs="+", required=True)
    ap.add_argument("--fold", type=int, help="keep the TRAINING side of this fold (purged), of --k folds")
    ap.add_argument("--k", type=int, default=2)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    qs = [q for d in args.pools for q in read_pools(d) if q["type"] != "no_answer"]
    idp = id_pages(Path("data/private/synth/visits.jsonl"))
    for q in qs:
        q["keys"] = answer_keys(q, idp)
        if q.get("narrow_ids"):
            q["window_ids"], q["expected_ids"] = q["expected_ids"], q["narrow_ids"]
    if args.fold is not None:
        tr, te = folds(qs, args.k)[args.fold]
        print(f"fold {args.fold}/{args.k}: train {len(tr)}, held out {len(te)}, purged {len(qs) - len(tr) - len(te)}")
        (args.out).mkdir(parents=True, exist_ok=True)
        (args.out / "heldout_ids.txt").write_text("\n".join(qs[i]["id"] for i in te) + "\n")
        qs = [qs[i] for i in tr]
    rng = random.Random(args.seed)
    facts = Facts()
    rows = [r for q in qs for r in build(q, rng, facts)]
    df = pd.DataFrame(rows)
    df["query"] = df["query"].astype(object)
    args.out.mkdir(parents=True, exist_ok=True)
    df.to_parquet(args.out / "train.parquet")
    sizes = df.groupby("group").size()
    print(f"{df.group.nunique()} groups, {len(df)} rows, {sizes.mean():.1f} per group -> {args.out}")


if __name__ == "__main__":
    main()
