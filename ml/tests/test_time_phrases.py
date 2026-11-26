from datetime import datetime
from zoneinfo import ZoneInfo

from breadcrumbs_ml.training.time_phrases import phrases, phrases_containing

TZ = "America/Chicago"
Z = ZoneInfo(TZ)
NOW = datetime(2026, 11, 3, 10, 0, tzinfo=Z)  # the time-rules worked-example now


def by_text():
    return {p.text: p for p in phrases(NOW, TZ)}


def test_yesterday_is_local_calendar_day():
    p = by_text()["yesterday"]
    assert p.start == datetime(2026, 11, 2, 0, 0, tzinfo=Z) and p.end == datetime(2026, 11, 3, 0, 0, tzinfo=Z)


def test_dst_day_is_25_hours():
    p = by_text()["2 days ago"]  # Nov 1, 2026: DST ends
    assert (p.end - p.start).total_seconds() == 25 * 3600


def test_last_week_is_previous_monday_to_sunday():
    p = by_text()["last week"]
    assert p.start == datetime(2026, 10, 26, tzinfo=Z) and p.end == datetime(2026, 11, 2, tzinfo=Z)


def test_end_exclusive():
    names = {p.text for p in phrases_containing(datetime(2026, 11, 2, 0, 0, tzinfo=Z), NOW, TZ)}
    assert "yesterday" in names and "2 days ago" not in names


def test_last_month_and_named_day():
    t = by_text()
    assert t["last month"].start == datetime(2026, 10, 1, tzinfo=Z)
    assert t["on October 20"].contains(datetime(2026, 10, 20, 23, 59, tzinfo=Z))
    assert "this afternoon" not in t  # now is 10 am
