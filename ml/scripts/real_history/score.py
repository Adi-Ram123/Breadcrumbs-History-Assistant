"""Score questions against the running backend (needs DEBUG_FIXED_NOW=1). Prints aggregates only:
per-type R@1 / R@5 with 95% bootstrap CIs and mean latency. No question, title or URL is printed.
usage: uv run python ml/scripts/real_history/score.py data/private/real/q/short.jsonl --base http://localhost:8000
The backend must run with DEBUG_FIXED_NOW=1 (each question is asked at its own now)."""
import argparse
import json
import random
import time
import urllib.request
from collections import defaultdict

ap = argparse.ArgumentParser()
ap.add_argument("questions")
ap.add_argument("--base", default="http://localhost:8000")
ap.add_argument("--save", help="per-question hits (ids only), kept local")
ap.add_argument("--db", default="data/private/real.db", help="for run equivalence: same page/query within 10 min")
a = ap.parse_args()


def ask(q):
    body = json.dumps({"question": q["question"], "tz": q.get("tz", "America/Chicago"), "now": q["now"]}).encode()
    req = urllib.request.Request(a.base + "/ask", body, {"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return [x["id"] for x in json.load(r)["results"]]


def ci(xs, n=2000):
    rng = random.Random(0)
    ms = sorted(sum(rng.choice(xs) for _ in xs) / len(xs) for _ in range(n))
    return ms[int(0.025 * n)], ms[int(0.975 * n)]


qs = [json.loads(x) for x in open(a.questions) if x.strip()]
import sqlite3
rows = sqlite3.connect(a.db).execute("select id, kind, coalesce(page_id, ''), coalesce(query, ''), visit_time_ms from entries order by visit_time_ms").fetchall()
run_of, last = {}, {}
for i, k, p, qq, t in rows:  # runs: same page (visits) or query (searches), gaps under 10 minutes
    key = (k, p if k == "visit" else qq)
    prev = last.get(key)
    rid = prev[0] if prev and t - prev[1] < 600_000 else i
    last[key] = (rid, t)
    run_of[i] = rid
hits, lat, saved = defaultdict(lambda: ([], [], [])), [], []
for q in qs:
    t = time.time()
    ids = ask(q)
    lat.append(time.time() - t)
    exp = {run_of.get(x, x) for x in (q.get("narrow_ids") or q["expected_ids"])}
    got = [run_of.get(x, x) for x in ids]
    h1, h5, h10 = bool(got) and got[0] in exp, bool(set(got[:5]) & exp), bool(set(got[:10]) & exp)
    for k in (q["type"], "all"):
        hits[k][0].append(h1)
        hits[k][1].append(h5)
        hits[k][2].append(h10)
    saved.append({"id": q["id"], "type": q["type"], "r1": h1, "r5": h5, "r10": h10})
for k in sorted(hits, key=lambda k: (k == "all", k)):
    r1, r5, r10 = hits[k]
    lo, hi = ci(r1)
    print(f"{k:11s} n={len(r1):3d}  R@1 {sum(r1)/len(r1):.2f} [{lo:.2f}, {hi:.2f}]  R@5 {sum(r5)/len(r5):.2f}  R@10 {sum(r10)/len(r10):.2f}")
print(f"mean latency {sum(lat)/len(lat):.2f}s")
if a.save:
    open(a.save, "w").write("".join(json.dumps(s) + "\n" for s in saved))
