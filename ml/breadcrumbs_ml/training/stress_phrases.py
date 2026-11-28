"""Natural, loosely worded time references for the held-out stress set (overfitting check).

The dev/test questions use a fixed list of parser-friendly phrases ("2 days ago", "yesterday
afternoon", "last night", ...). The stress set instead gives the question writer a *meaning*
(a window) plus a few casual ways to say it, and forbids the fixed phrases. Each meaning has an
exact [start, end) window in the user's timezone, so labels stay exact.

Windows (days are local calendar days; parts of the day follow time_phrases: morning 05-12,
afternoon 12-18, evening/night 18-24):
  night_before_last   day-2 18:00 .. day-1 05:00
  weekend             the most recent Saturday 00:00 .. Monday 00:00 that ended before today
  couple_days_back    day-3 00:00 .. day-1 00:00 (two calendar days)
  week_before_last    Monday two weeks before this week's Monday .. the Monday after
  <wd>_morning        05-12 on a weekday 2-6 days ago
  <wd>_after_lunch    12-15 on a weekday 2-6 days ago
  <wd>_evening        18-24 on a weekday 2-6 days ago
  yesterday_lunch     12-14 yesterday
  yesterday_late      21:00 yesterday .. 02:00 today
  earlier_today       05:00 today .. now (only once now is past noon)
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WD = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Fixed phrases the dev/test writer had to copy verbatim; a stress question must not contain any.
FIXED = [r"\b\d+ days ago\b", r"\b(two|three|four|five|six) days ago\b", r"\byesterday (morning|afternoon)\b",
         r"\bthis (morning|afternoon|evening|week)\b", r"\blast night\b", r"\blast week\b",
         r"\b(two|three) weeks ago\b", r"\bin the last \d+ days\b", r"\bearlier this month\b", r"\blast month\b"]


@dataclass(frozen=True)
class StressPhrase:
    key: str
    meaning: str  # what the writer is told, in plain words (no clock hours, so they do not leak into questions)
    ways: tuple[str, ...]  # casual ways to say it (the writer picks or varies one)
    cue: str  # regex: the question must carry this time cue
    start: datetime
    end: datetime

    def contains(self, t: datetime) -> bool:
        return self.start <= t.astimezone(UTC) < self.end


def _at(d: date, zone: ZoneInfo, hour: int = 0) -> datetime:
    return datetime.combine(d, time(hour), zone).astimezone(UTC)


def _wd_re(name: str) -> str:
    # weekday stem, so 'tues', 'wed', 'thurs', 'sat' and misspellings like 'tuesdy' pass
    return rf"\b{name[:3].lower()}"


def stress_phrases(now: datetime, tz: str) -> list[StressPhrase]:
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    nowu = now.astimezone(UTC)
    d1, d2, d3 = (today - timedelta(days=n) for n in (1, 2, 3))
    out = [
        StressPhrase("night_before_last", f"the night before last ({WD[d2.weekday()]} night)",
                     ("the night before last", "the other night, not last night but the one before",
                      f"{WD[d2.weekday()]} night", "night before last"),
                     rf"night|{_wd_re(WD[d2.weekday()])}", _at(d2, zone, 18), _at(d1, zone, 5)),
        StressPhrase("couple_days_back", "a couple of days ago",
                     ("a couple of days back", "a couple days ago", "a few days back", "the other day"),
                     r"couple|few|other day|days back|days ago", _at(d3, zone), _at(d1, zone)),
    ]
    sat = today - timedelta(days=(today.weekday() - 5) % 7 or 7)
    if sat + timedelta(days=2) > today:  # today is Saturday or Sunday: take the weekend before
        sat -= timedelta(days=7)
    out.append(StressPhrase("weekend", "over the weekend",
                            ("over the weekend", "this past weekend", "on the weekend", "sometime saturday or sunday"),
                            r"week-?end|saturday|sunday|sat\b|sun\b", _at(sat, zone), _at(sat + timedelta(days=2), zone)))
    monday = today - timedelta(days=today.weekday())
    wbl = monday - timedelta(days=14)
    out.append(StressPhrase("week_before_last", "the week before last",
                            ("the week before last", "the week before last week", "a couple weeks back, that week",
                             "two weeks back"),
                            r"week", _at(wbl, zone), _at(wbl + timedelta(days=7), zone)))
    for n in range(2, 7):
        d = today - timedelta(days=n)
        w = WD[d.weekday()]
        for key, (a, b), meaning, ways in [
            ("morning", (5, 12), f"{w} morning",
             (f"{w} morning-ish", f"{w} morning", f"sometime {w} morning", f"early on {w}")),
            ("after_lunch", (12, 15), f"right after lunch on {w}",
             (f"right after lunch on {w}", f"{w} just after lunch", f"early {w} afternoon", f"{w} around lunchtime")),
            ("evening", (18, 24), f"{w} evening",
             (f"{w} evening", f"{w} night", f"late on {w}", f"{w} after dinner")),
        ]:
            end = _at(d + timedelta(days=1), zone) if b == 24 else _at(d, zone, b)
            out.append(StressPhrase(f"{w.lower()}_{key}", meaning, ways, _wd_re(w), _at(d, zone, a), end))
    out.append(StressPhrase("yesterday_lunch", "yesterday around lunch",
                            ("yesterday around lunch", "yesterday at lunch", "over lunch yesterday", "yday at lunchtime"),
                            r"lunch|noon|midday", _at(d1, zone, 12), _at(d1, zone, 14)))
    out.append(StressPhrase("yesterday_late", "late yesterday night",
                            ("late yesterday", "really late yesterday", "late last nite", "past 9 yesterday night"),
                            r"late|nite|night|\b(9|10|11)\s*(pm)?\b", _at(d1, zone, 21), _at(today, zone, 2)))
    if nowu > _at(today, zone, 12):
        out.append(StressPhrase("earlier_today", "earlier today",
                                ("earlier today", "earlier on today", "sometime today", "today before lunch or so"),
                                r"today|2day", _at(today, zone, 5), nowu))
    return [p for p in out if p.start < min(p.end, nowu)]
