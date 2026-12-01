"""One stage vs two stages: time until ranked rows, through the app's own parser, executor and reranker.

two-stage: the candidate pool from reranker.json (top `rerank_k` by meaning + newest + coverage), as served.
one-stage: rerank_k = every entry, so the reranker scores the whole history.
--sweep adds more rerank_k values to time (for the time vs. entries-reranked curve).

Each question: one warm-up run, then --reps timed runs per config in alternating order; the median run is kept.
On a history with expected_ids (owner's real questions), R@1 is recorded too. Prints aggregates only; the
per-question rows (ids and timings, no titles or URLs) go to --out. Run from the repo root:

  uv run python ml/scripts/latency/bench_stages.py --db data/private/real.db \
      --questions data/private/real/q/short.jsonl --n 20 --reps 3 --out data/private/latency_real.jsonl
  uv run python ml/scripts/latency/bench_stages.py --db data/private/synth50k.db \
      --questions data/private/real/q/short.jsonl --now-latest --n 5 --reps 1 \
      --sweep 1000,4000,16000 --out ml/research/results/latency/synth50k.jsonl
"""

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))

import app.executor as ex  # noqa: E402
from app.db.connection import connect  # noqa: E402
from app.registry import build_embedder, build_parser, build_reranker  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--db", required=True)
ap.add_argument("--questions", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--embedder", default="ml/models/retriever/snowflake-ft-first-stage-snowflake")
ap.add_argument("--reranker", default="ml/models/reranker/ltr-v5")
ap.add_argument("--types", default="topic,search_topic,topic_weekday,video,site")
ap.add_argument("--n", type=int, default=20, help="questions to time (only those with a topic count)")
ap.add_argument("--reps", type=int, default=3)
ap.add_argument("--now-latest", action="store_true", help="ask at the db's newest entry (synthetic history)")
ap.add_argument("--sweep", default="", help="comma list of extra rerank_k values")
a = ap.parse_args()

parser = build_parser("rules")
embedder = build_embedder(a.embedder)
reranker = build_reranker(a.reranker)
pool = dict(reranker.pool)
conn = connect(a.db)
n_entries = conn.execute("select count(*) from entries").fetchone()[0]

# stage timers: the first-stage cosine and the reranker call (it reports its cross-encoder / LightGBM split)
T: dict = {}
_topic_scores, _score = ex._topic_scores, reranker.score


def timed_topic(*args, **kw):
    t = time.perf_counter()
    out = _topic_scores(*args, **kw)
    T["retrieve_ms"] = (time.perf_counter() - t) * 1000
    return out


def timed_score(q, cands, now, tz):
    t = time.perf_counter()
    out = _score(q, cands, now, tz)
    T["rerank_total_ms"] = (time.perf_counter() - t) * 1000
    T["n_candidates"] = len(cands)
    T.update(reranker.last_timing)
    return out


ex._topic_scores = timed_topic
reranker.score = timed_score

# run equivalence for R@1 (same page or query within 10 min), as in ml/scripts/real_history/score.py
run_of, last = {}, {}
for i, k, p, qq, t in conn.execute(
    "select id, kind, coalesce(page_id,''), coalesce(query,''), visit_time_ms from entries order by visit_time_ms"
):
    key = (k, p if k == "visit" else qq)
    prev = last.get(key)
    rid = prev[0] if prev and t - prev[1] < 600_000 else i
    last[key] = (rid, t)
    run_of[i] = rid

latest = conn.execute("select max(visit_time_ms) from entries").fetchone()[0]
types = set(a.types.split(","))
qs = [json.loads(x) for x in open(a.questions) if x.strip()]
qs = [q for q in qs if q["type"] in types]


def run(q, k):
    tz = q.get("tz", "America/Chicago")
    now = datetime.fromtimestamp(latest / 1000, ZoneInfo(tz)) if a.now_latest else datetime.fromisoformat(q["now"])
    T.clear()
    t0 = time.perf_counter()
    intent = parser.parse(q["question"], now, tz)
    t1 = time.perf_counter()
    res = ex.execute(conn, intent, embedder, tz, reranker=reranker, now=now, question=q["question"],
                     **{**pool, "rerank_k": k})
    t2 = time.perf_counter()
    if "n_candidates" not in T:
        return None  # no topic: no model ran, the same either way
    r = {"parse_ms": (t1 - t0) * 1000, "execute_ms": (t2 - t1) * 1000, **T, "ids": [x.id for x in res]}
    r["other_ms"] = r["execute_ms"] - r.get("retrieve_ms", 0) - r["rerank_total_ms"]  # pool + history facts
    if not a.now_latest:
        exp = {run_of.get(x, x) for x in (q.get("narrow_ids") or q["expected_ids"])}
        got = [run_of.get(x, x) for x in r["ids"]]
        r["r1"] = bool(got) and got[0] in exp
    return r


if qs:  # warm up the models (the first MPS call compiles)
    run(qs[0], pool["rerank_k"])

configs = {"two-stage": pool["rerank_k"], "one-stage": n_entries + 1}
for s in filter(None, a.sweep.split(",")):
    configs[f"k={s}"] = int(s)

rows = []
with open(a.out, "w") as f:
    for q in qs:
        if len(rows) >= a.n:
            break
        names = list(configs)
        if run(q, configs[names[0]]) is None:  # warm-up for this question; no topic -> skip
            continue
        reps: dict = {n: [] for n in names}
        for rep in range(a.reps):  # alternate the order so neither config always runs warm
            for n in (names if rep % 2 == 0 else names[::-1]):
                reps[n].append(run(q, configs[n]))
        out = {n: sorted(rs, key=lambda r: r["execute_ms"])[len(rs) // 2] for n, rs in reps.items()}
        row = {"id": q["id"], "type": q["type"], **out}
        f.write(json.dumps(row) + "\n")
        f.flush()
        rows.append(row)
        print(f"{len(rows):3d} {q['type']:13s} " + "  ".join(
            f"{n}: {o['n_candidates']:5d} cands {o['execute_ms'] / 1000:6.2f}s" for n, o in out.items()), flush=True)

print(f"\ndb entries={n_entries}  questions timed={len(rows)}")
for name in configs:
    rs = [r[name] for r in rows]
    if not rs:
        continue
    med = lambda key: statistics.median(x.get(key, 0) for x in rs)  # noqa: E731
    line = (f"{name:10s} cands {med('n_candidates'):7.0f}  rows-ready median {med('parse_ms') + med('execute_ms'):8.0f} ms"
            f"  [retrieve {med('retrieve_ms'):6.0f}  pool/facts {med('other_ms'):6.0f}"
            f"  cross-enc {med('cross_encoder_ms'):7.0f}  lgbm {med('features_lgbm_ms'):5.0f}]")
    if "r1" in rs[0]:
        line += f"  R@1 {sum(x['r1'] for x in rs) / len(rs):.2f}"
    print(line)
