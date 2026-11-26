"""Short, owner-style test questions from a local history DB, with fixed templates. Writes JSONL; prints counts only.
usage: uv run python ml/scripts/real_history/make_questions.py data/private/real.db data/private/real/q/short.jsonl
The questions and answers stay in data/private (gitignored); only counts are printed."""
import argparse
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ap = argparse.ArgumentParser()
ap.add_argument("db")
ap.add_argument("out")
ap.add_argument("--n", type=int, default=140)
ap.add_argument("--seed", type=int, default=11)
a = ap.parse_args()
z = ZoneInfo("America/Chicago")
rng = random.Random(a.seed)
rows = sqlite3.connect(a.db).execute(
    "select id, kind, url, coalesce(title,''), coalesce(query,''), visit_time_ms from entries order by visit_time_ms").fetchall()
STOP = set("the a an and or of to in on for with from at by is are was be how what why when where who your you my i it this "
           "that new tab page home login sign search google results video videos youtube reddit com www http https".split())
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def words(s):
    return [w for w in re.findall(r"[a-z][a-z0-9+#.-]{3,}", s.lower()) if w not in STOP]


def host(u):
    return (urlsplit(u).hostname or "").removeprefix("www.")


def brand(h):
    p = [x for x in h.split(".") if x not in ("com", "org", "net", "io", "ai", "edu", "co", "app", "dev", "old", "m", "en", "us")]
    return p[-1] if p else h


def day_bounds(d):
    a0 = datetime.combine(d, datetime.min.time(), z).timestamp() * 1000
    return a0, a0 + 86_400_000


df = Counter(w for r in rows for w in set(words(r[3] + " " + r[4])))
out = []


def add(t, q, now_ms, gold):
    if gold:
        out.append({"id": f"short-{len(out):03d}", "type": t, "question": q, "tz": "America/Chicago",
                    "now": datetime.fromtimestamp(now_ms / 1000, z).isoformat(), "expected_ids": sorted(gold)})


def past_weekday(now_ms):
    """A day 2-6 days before now (named by weekday, unambiguous inside the past week)."""
    d = datetime.fromtimestamp(now_ms / 1000, z).date() - timedelta(days=rng.randint(2, 6))
    return d, DAYS[d.weekday()]


TYPES = ["topic", "topic", "search_topic", "video", "site", "site", "last_search", "day", "today",
         "weekday", "weekday_order", "weekday_order", "topic_weekday"]
lo, hi = rows[len(rows) // 3][5], rows[-1][5] + 60_000
tries = 0
while len(out) < a.n and tries < 20000:
    tries += 1
    now_ms = rng.randint(lo, hi)
    before = [r for r in rows if r[5] <= now_ms]
    t = rng.choice(TYPES)
    if t in ("topic", "search_topic"):
        pool = [r for r in before if (r[1] == "search") == (t == "search_topic")]
        ws = [w for r in pool for w in words(r[3] + " " + r[4]) if 1 <= df[w] <= 8]
        if not ws:
            continue
        w = rng.choice(ws)
        gold = {r[0] for r in before if w in (r[3] + " " + r[4]).lower() and (t != "search_topic" or r[1] == "search")}
        q = rng.choice([f"what did I find about {w}", f"what did I read about {w}", f"{w} page"]) if t == "topic" else \
            rng.choice([f"what did I search about {w}", f"my {w} search"])
        add(t, q, now_ms, gold)
    elif t == "video":
        v = [r for r in before if r[1] == "visit" and host(r[2]).endswith("youtube.com") and "watch" in r[2]]
        if v:
            add(t, rng.choice(["what was the last video I watched", "last video I watched", "last youtube video"]), now_ms, {v[-1][0]})
    elif t == "site":
        by = defaultdict(list)
        for r in before:
            if r[1] == "visit":
                by[brand(host(r[2]))].append(r)
        c = [s for s, v in by.items() if len(v) >= 2 and s.isalpha() and s != "google"]
        if c:
            s = rng.choice(c)
            add(t, rng.choice([f"last {s} page I visited", f"what was the last {s} page", f"last thing on {s}"]), now_ms, {by[s][-1][0]})
    elif t == "last_search":
        s = [r for r in before if r[1] == "search"]
        if s:
            add(t, rng.choice(["what did I last search", "my last search", "last thing I googled"]), now_ms, {s[-1][0]})
    elif t == "day":
        b0, b1 = day_bounds(datetime.fromtimestamp(now_ms / 1000, z).date() - timedelta(days=1))
        add(t, rng.choice(["what did I look at yesterday", "what was I doing yesterday", "yesterday's pages"]), now_ms,
            {r[0] for r in before if b0 <= r[5] < b1})
    elif t == "today":
        b0, _ = day_bounds(datetime.fromtimestamp(now_ms / 1000, z).date())
        td = [r for r in before if r[5] >= b0]
        if len(td) >= 3:
            first = rng.random() < 0.5
            add(t, "first page I opened today" if first else "last page I opened today", now_ms, {(td[0] if first else td[-1])[0]})
    else:
        d, name = past_weekday(now_ms)
        b0, b1 = day_bounds(d)
        on = [r for r in before if b0 <= r[5] < b1]
        if len(on) < 3:
            continue
        if t == "weekday":
            add(t, rng.choice([f"what did I look at on {name}", f"what was I doing {name}", f"{name}'s pages"]), now_ms, {r[0] for r in on})
        elif t == "weekday_order":
            first = rng.random() < 0.5
            q = rng.choice([f"first page I opened {name}", f"what did I open first on {name}"]) if first else \
                rng.choice([f"last page I opened on {name}", f"what was the last thing I looked at {name}"])
            add(t, q, now_ms, {(on[0] if first else on[-1])[0]})
        else:
            ws = [w for r in on for w in words(r[3] + " " + r[4]) if 1 <= df[w] <= 8]
            if not ws:
                continue
            w = rng.choice(ws)
            add(t, rng.choice([f"what did I find about {w} on {name}", f"{w} page from {name}"]), now_ms,
                {r[0] for r in on if w in (r[3] + " " + r[4]).lower()})
open(a.out, "w").write("".join(json.dumps(r) + "\n" for r in out))
print(len(out), "short questions:", dict(Counter(r["type"] for r in out)))
