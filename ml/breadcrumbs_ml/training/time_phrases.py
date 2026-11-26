"""Time phrases with their exact ranges, for writing time-phrase training questions.

Follows docs/time-rules.md: ranges are [start, end) in the user's timezone, day
boundaries are local midnights (a DST day is 23 or 25 hours), "N days ago" is one
calendar day, "last week" is the previous Monday through Sunday. Rules the file
lists without a worked example are defined here and should be confirmed there:

- this week: Monday 00:00 of the current week until now
- last N days: the N calendar days before today, plus today until now
- last night: yesterday 18:00 until today 05:00
- last month: the previous calendar month
- this morning / afternoon / evening: today 05-12, 12-18, 18-24
- on <Weekday>: the most recent such day before today (2-6 days ago)
- on <Month> <D>: that calendar day; in <Month>: that calendar month
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
NUMBERS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}


@dataclass(frozen=True)
class TimePhrase:
    text: str
    start: datetime
    end: datetime

    def contains(self, t: datetime) -> bool:
        return self.start <= t.astimezone(UTC) < self.end


def _at(d: date, zone: ZoneInfo, hour: int = 0) -> datetime:
    # UTC, so comparisons are by instant (same-tzinfo datetimes compare by wall clock).
    return datetime.combine(d, time(hour), zone).astimezone(UTC)


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def phrases(now: datetime, tz: str) -> list[TimePhrase]:
    """Every phrase this module knows, resolved for `now` in `tz`."""
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    now = now.astimezone(UTC)
    day = lambda d: (_at(d, zone), _at(d + timedelta(days=1), zone))  # noqa: E731
    out = [TimePhrase("today", *day(today)), TimePhrase("yesterday", *day(today - timedelta(days=1)))]
    for part, (a, b) in {"this morning": (5, 12), "this afternoon": (12, 18), "this evening": (18, 24)}.items():
        end = _at(today + timedelta(days=1), zone) if b == 24 else _at(today, zone, b)
        if _at(today, zone, a) < now:
            out.append(TimePhrase(part, _at(today, zone, a), min(end, now)))
    y = today - timedelta(days=1)
    for part, (a, b) in {"yesterday morning": (5, 12), "yesterday afternoon": (12, 18)}.items():
        out.append(TimePhrase(part, _at(y, zone, a), _at(y, zone, b)))
    out.append(TimePhrase("last night", _at(y, zone, 18), _at(today, zone, 5)))
    for n in range(2, 7):
        d = today - timedelta(days=n)
        out.append(TimePhrase(f"{n} days ago", *day(d)))
        out.append(TimePhrase(f"on {WEEKDAYS[d.weekday()]}", *day(d)))
        out.append(TimePhrase(f"last {WEEKDAYS[d.weekday()]}", *day(d)))
    monday = today - timedelta(days=today.weekday())
    out.append(TimePhrase("this week", _at(monday, zone), now))
    out.append(TimePhrase("last week", _at(monday - timedelta(days=7), zone), _at(monday, zone)))
    for n in (3, 7):
        out.append(TimePhrase(f"in the last {n} days", _at(today - timedelta(days=n), zone), now))
    for n in (2, 3):
        a = monday - timedelta(days=7 * n)
        out.append(TimePhrase(f"{NUMBERS[n]} weeks ago", _at(a, zone), _at(a + timedelta(days=7), zone)))
    this_month = _month_start(today)
    last_month = _month_start(this_month - timedelta(days=1))
    out.append(TimePhrase("last month", _at(last_month, zone), _at(this_month, zone)))
    out.append(TimePhrase("earlier this month", _at(this_month, zone), _at(today, zone)))
    m = last_month
    for _ in range(5):
        out.append(TimePhrase(f"in {MONTHS[m.month - 1]}", _at(m, zone), _at(_next_month(m), zone)))
        m = _month_start(m - timedelta(days=1))
    for n in range(2, 60):
        d = today - timedelta(days=n)
        out.append(TimePhrase(f"on {MONTHS[d.month - 1]} {d.day}", *day(d)))
    return [p for p in out if p.start < p.end]


def phrases_containing(visit: datetime, now: datetime, tz: str) -> list[TimePhrase]:
    return [p for p in phrases(now, tz) if p.contains(visit)]
