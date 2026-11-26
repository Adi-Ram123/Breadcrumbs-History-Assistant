"""Synthetic time-phrase data for the history-feature reranker (app plan, step 2).

Pages and questions come from the research data (ORCAS pages, Qwen training questions, Llama test
questions). Visit times are synthetic. A timed question names when the page was seen
("... yesterday?"); its candidates are the page at that time (label 1), the same page at
other times (time negatives), look-alike pages at the right time, and random pages.
Untimed questions keep topic-only skills. Output rows carry raw history facts, so the
same file trains Option 1 (features as text) and Option 2 (features as data).

usage: uv run python -m breadcrumbs_ml.training.build_synthetic --research DIR --out data/train/synthetic
"""

import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from breadcrumbs_ml.training.time_phrases import phrases_containing

TZS = ["America/Chicago", "America/Chicago", "America/New_York", "America/Los_Angeles", "Europe/London"]
# More specific phrases are drawn more often; month-level ones teach coarse ranges.
SPECIFIC = ("today", "yesterday", "this ", "last night", "days ago", "on ", "last ")


def visit_offset_days(rng: random.Random) -> float:
    r = rng.random()
    if r < 0.35:
        return rng.uniform(0, 2)
    if r < 0.7:
        return rng.uniform(2, 10)
    if r < 0.9:
        return rng.uniform(10, 40)
    return rng.uniform(40, 150)


def pick_phrase(rng, visit, now, tz):
    ps = phrases_containing(visit, now, tz)
    if not ps:
        return None
    weights = [3.0 if p.text.startswith(SPECIFIC) else 1.0 for p in ps]
    return rng.choices(ps, weights)[0]


def compose(rng, question: str, keyword: str, phrase: str | None) -> str:
    q = question.strip()
    if phrase is None:
        return q
    stem = q.rstrip("?.! ")
    form = rng.random()
    if form < 0.4:
        return f"{stem} {phrase}?"
    if form < 0.6:
        return f"{phrase[0].upper()}{phrase[1:]}, {stem[0].lower()}{stem[1:]}?"
    if form < 0.8:
        return f"What was that page about {keyword} I looked at {phrase}?"
    return f"{stem}? I think I saw it {phrase}."


def time_outside(rng, phrase, now, tries=20):
    for _ in range(tries):
        t = now - timedelta(days=visit_offset_days(rng), minutes=rng.randint(0, 1439))
        if phrase is None or not phrase.contains(t):
            return t
    return None


def time_inside(rng, phrase, now):
    if phrase is None:
        return now - timedelta(days=visit_offset_days(rng))
    end = min(phrase.end, now)
    span = (end - phrase.start).total_seconds()
    return phrase.start + timedelta(seconds=rng.uniform(0, max(span - 1, 0)))


def row(group, question, now, tz, doc, t, label, kind_role, rng, phrase):
    title, url = doc
    return {
        "group": group, "question": question, "now": now.isoformat(), "tz": tz,
        "title": title, "url": url, "kind": "visit",
        "visit_time_ms": int(t.timestamp() * 1000),
        "visit_count": 1 + int(rng.expovariate(1.0)), "from_search": rng.random() < 0.3,
        "label": label, "role": kind_role,
        "phrase": phrase.text if phrase else None,
        "range_start": phrase.start.isoformat() if phrase else None,
        "range_end": phrase.end.isoformat() if phrase else None,
    }


def sample_now(rng):
    base = datetime(2026, 1, 15, tzinfo=UTC)
    return base + timedelta(days=rng.uniform(0, 300), minutes=rng.randint(0, 1439))


def build_group(rng, gid, question, keyword, target_doc, look_docs, random_docs, timed, n_random):
    tz = rng.choice(TZS)
    now = sample_now(rng)
    phrase = None
    t = None
    for _ in range(10):
        t = now - timedelta(days=visit_offset_days(rng), minutes=rng.randint(0, 600))
        phrase = pick_phrase(rng, t, now, tz) if timed else None
        if phrase is not None or not timed:
            break
    if timed and phrase is None:
        return []
    q = compose(rng, question, keyword, phrase.text if phrase else None)
    rows = [row(gid, q, now, tz, target_doc, t, 1, "target", rng, phrase)]
    if timed:
        for _ in range(2):
            t2 = time_outside(rng, phrase, now)
            if t2 is not None:
                rows.append(row(gid, q, now, tz, target_doc, t2, 0, "same_page_wrong_time", rng, phrase))
    for d in look_docs:
        rows.append(row(gid, q, now, tz, d, time_inside(rng, phrase, now), 0, "lookalike", rng, phrase))
    for d in random_docs[:n_random]:
        when = time_inside(rng, phrase, now) if rng.random() < 0.5 else time_outside(rng, phrase, now) or now
        rows.append(row(gid, q, now, tz, d, when, 0, "random", rng, phrase))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--research", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("data/train/synthetic"))
    ap.add_argument("--n-train", type=int, default=20000)
    ap.add_argument("--n-test", type=int, default=600)
    ap.add_argument("--timed-share", type=float, default=0.7)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    data = pd.read_parquet(args.research / "data" / "data.parquet")
    splits = pd.read_parquet(args.research / "data" / "splits.parquet")
    data = data.merge(splits, on="qid")
    docs = dict(zip(data.answer_did, zip(data.title.fillna(""), data.url)))
    all_dids = list(docs)
    neg_files = sorted((args.research / "models" / "checkpoints").glob("lookalike_negatives_*.parquet"))
    look = {}
    if neg_files:
        nf = pd.read_parquet(neg_files[-1])
        look = {q: [d for d in dids if d in docs] for q, dids in zip(nf.qid, nf.negative_dids)}
    by_domain: dict[str, list[str]] = {}
    for did, (_, url) in docs.items():
        by_domain.setdefault(url.split("/")[0], []).append(did)
    hist = pd.read_parquet(args.research / "data" / "histories.parquet")
    hist = dict(zip(hist.qid, hist.history_dids))
    args.out.mkdir(parents=True, exist_ok=True)

    train = data[(data.split == "train") & data.train_question.notna()].sample(frac=1, random_state=args.seed)
    rows, gid = [], 0
    for r in train.head(args.n_train).itertuples():
        timed = rng.random() < args.timed_share
        same_site = [d for d in by_domain.get(r.url.split("/")[0], []) if d != r.answer_did]
        mined = look.get(r.qid, []) + rng.sample(same_site, min(2, len(same_site)))
        looks = [docs[d] for d in mined][:2]
        rands = [docs[d] for d in rng.sample(all_dids, 4) if d != r.answer_did]
        rows += build_group(rng, f"tr{gid}", r.train_question, r.query, docs[r.answer_did], looks, rands, timed, 3)
        gid += 1
    pd.DataFrame(rows).to_parquet(args.out / "train.parquet")

    test = data[(data.split == "test") & data.test_question.notna()].sample(frac=1, random_state=args.seed)
    rows = []
    for i, r in enumerate(test.head(args.n_test).itertuples()):
        timed = i % 10 < 7
        h = [d for d in hist.get(r.qid, []) if d != r.answer_did and d in docs]
        looks, rands = [docs[d] for d in h[:30]], [docs[d] for d in h[100:117]]
        rows += build_group(rng, f"te{i}", r.test_question, r.query, docs[r.answer_did], looks, rands, timed, 17)
    pd.DataFrame(rows).to_parquet(args.out / "test.parquet")
    (args.out / "meta.json").write_text(json.dumps(vars(args), default=str, indent=1))
    print(args.out, "train groups", gid, "test groups", len(test.head(args.n_test)))


if __name__ == "__main__":
    main()
