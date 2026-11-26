"""A synthetic six-month browsing history, in the same format as import_chrome_history.py writes.

Stand-in for the user's real history while it cannot be read. Pages and their search queries come
from the research data (ORCAS). Each day has a few sessions; an event is a Google search followed by the
result page, a new page by link, or a return to an earlier page (some pages are favourites that
come back often, so frequency questions have answers). Times are local to `--tz`.

usage: uv run python -m breadcrumbs_ml.training.synth_history --research DIR --out data/private/synth/visits.jsonl
"""

import argparse
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import pandas as pd


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--research", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("data/private/synth/visits.jsonl"))
    ap.add_argument("--start", default="2026-06-01")
    ap.add_argument("--end", default="2026-11-26")
    ap.add_argument("--tz", default="America/Chicago")
    ap.add_argument("--pages", type=int, default=12000)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    zone = ZoneInfo(args.tz)

    data = pd.read_parquet(args.research / "data" / "data.parquet", columns=["query", "title", "url"])
    data = data[data.title.fillna("").str.len() > 3].drop_duplicates("url").sample(n=args.pages, random_state=args.seed)
    pool = list(zip(data.title, data.url, data["query"]))
    rng.shuffle(pool)
    favourites = pool[:40]
    fresh = iter(pool[40:])
    seen: list[tuple] = []
    out = []

    def emit(t, url, title, query, transition, from_url):
        out.append({"url": url, "title": title, "visit_time": t.isoformat(), "query": query,
                    "transition": transition, "from_url": from_url, "duration_s": round(rng.uniform(5, 600), 1)})

    d = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    while d <= end:
        for _ in range(rng.choice([2, 3, 4, 4, 5])):
            hour = rng.choices([8, 9, 10, 12, 14, 16, 19, 20, 21, 22], [2, 3, 2, 2, 2, 2, 3, 3, 3, 2])[0]
            t = datetime(d.year, d.month, d.day, hour, rng.randint(0, 59), tzinfo=zone)
            for _ in range(rng.randint(4, 12)):
                t += timedelta(minutes=rng.randint(1, 9), seconds=rng.randint(0, 59))
                r = rng.random()
                if r < 0.12:
                    title, url, q = rng.choice(favourites)
                    emit(t, f"https://{url}", title, None, rng.choice(["typed", "link"]), None)
                elif r < 0.2 and seen:
                    title, url, q = rng.choice(seen)
                    emit(t, f"https://{url}", title, None, "link", None)
                else:
                    try:
                        title, url, q = next(fresh)
                    except StopIteration:
                        title, url, q = rng.choice(seen)
                    seen.append((title, url, q))
                    if r < 0.6:
                        surl = f"https://www.google.com/search?q={quote_plus(q)}"
                        emit(t, surl, f"{q} - Google Search", q, "generated", None)
                        t += timedelta(seconds=rng.randint(10, 90))
                        emit(t, f"https://{url}", title, None, "link", surl)
                    else:
                        emit(t, f"https://{url}", title, None, "link", None)
        d += timedelta(days=1)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(json.dumps(v) + "\n" for v in out))
    print(args.out, len(out), "visits,", sum(1 for v in out if v["query"]), "searches")


if __name__ == "__main__":
    main()
