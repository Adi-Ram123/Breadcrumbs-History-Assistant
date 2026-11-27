"""History order facts for pool candidates, as time-negatives' executor.order_facts defines them (offline, in ml):

day_rank        1 + the entries earlier on the same local calendar day (entries up to now)
latest_on_site  visits only: no later visit to the same site (www. ignored) up to now
day_left        entries after it on its day, up to now
part_rank       1 + the entries earlier in its part of the day (app.ports.PARTS)
part_left       entries after it in its part of the day, up to now

usage: uv run python -m breadcrumbs_ml.ltr.facts data/ltr/gen/train data/ltr/gen/dev ...   (rewrites pools.jsonl)
"""

import json
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def _site(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


class Facts:
    def __init__(self, visits: Path = Path("data/private/synth/visits.jsonl")) -> None:
        from breadcrumbs_ml.training.build_questions import History

        h = History([json.loads(x) for x in visits.read_text().splitlines() if x.strip()], "America/Chicago")
        self.times = h.times
        self.site_times: dict[str, list[int]] = defaultdict(list)
        for e in h.e:
            if e["kind"] == "visit":
                self.site_times[_site(e["url"])].append(e["ms"])

    def of(self, c: dict, now_ms: int, zone: ZoneInfo) -> tuple[int, bool | None, int, int, int]:
        from app.ports import part_bounds

        t = c["visit_time_ms"]
        local = datetime.fromtimestamp(t / 1000, zone)
        d0 = datetime.combine(local.date(), time(0), zone)
        d1 = datetime.combine(local.date() + timedelta(days=1), time(0), zone)
        a, b = part_bounds(local.hour)
        ms = lambda x: int(x.timestamp() * 1000)  # noqa: E731
        day0, day_end, p0 = ms(d0), ms(d1), ms(d0.replace(hour=a))
        p1 = day_end if b == 24 else ms(d0.replace(hour=b))
        cnt = lambda lo, hi: max(0, bisect_left(self.times, hi) - bisect_left(self.times, lo))  # noqa: E731  lo <= x < hi
        rank = cnt(day0, t) + 1
        day_left = cnt(t + 1, min(day_end, now_ms + 1))
        part_rank = cnt(p0, t) + 1
        part_left = cnt(t + 1, min(p1, now_ms + 1))
        latest = None
        if c["kind"] == "visit":
            st = self.site_times.get(_site(c["url"]), [])
            latest = bisect_right(st, now_ms) - bisect_right(st, t) == 0
        return rank, latest, day_left, part_rank, part_left

    def asked(self, c: dict, intent: dict | None, now_ms: int) -> dict:
        """executor.asked_facts offline: the parser facts of a (possibly shifted) candidate."""
        out = {"in_range": None, "range_rank": None, "range_left": None, "site_match": None, "kind_match": None}
        if not intent:
            return out
        t = c["visit_time_ms"]
        tr = intent.get("time_range")
        if tr:
            a, b = (int(datetime.fromisoformat(tr[k]).timestamp() * 1000) for k in ("start", "end"))
            out["in_range"] = a <= t < b
            if out["in_range"]:
                cnt = lambda lo, hi: max(0, bisect_left(self.times, hi) - bisect_left(self.times, lo))  # noqa: E731
                out["range_rank"] = cnt(a, t) + 1
                out["range_left"] = cnt(t + 1, min(b, now_ms + 1))
        if intent.get("site"):
            out["site_match"] = intent["site"] in _site(c["url"])  # as executor.site_of
        if intent.get("kind", "any") != "any":
            out["kind_match"] = c["kind"] == intent["kind"]
        return out

    def add(self, q: dict) -> dict:
        zone = ZoneInfo(q["tz"])
        now_ms = int(datetime.fromisoformat(q["now"]).timestamp() * 1000)
        for c in q["cands"]:
            c["day_rank"], c["latest_on_site"], c["day_left"], c["part_rank"], c["part_left"] = self.of(c, now_ms, zone)
        return q


def main() -> None:
    f = Facts()
    for d in map(Path, sys.argv[1:]):
        p = d / "pools.jsonl"
        lines = [json.dumps(f.add(json.loads(x))) + "\n" for x in p.read_text().splitlines()]
        tmp = p.with_suffix(".tmp")
        tmp.write_text("".join(lines))
        tmp.replace(p)
        print("facts added", d)


if __name__ == "__main__":
    main()
