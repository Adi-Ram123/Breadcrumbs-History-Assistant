from datetime import datetime
from zoneinfo import ZoneInfo

from app.ports import RerankCandidate
from breadcrumbs_ml.runtime.reranker import CrossEncoderReranker, feature_text, feature_text_v2

TZ = "America/Chicago"
Z = ZoneInfo(TZ)
NOW = datetime(2026, 10, 14, 10, 0, tzinfo=Z)  # a Wednesday


def cand(dt: datetime, count: int = 1, kind: str = "visit") -> RerankCandidate:
    return RerankCandidate(id="e", kind=kind, title="T", url="https://a.com/b", query="q" if kind == "search" else None,
                           visit_time_ms=int(dt.replace(tzinfo=Z).timestamp() * 1000), visit_count=count,
                           from_search=False)


def test_yesterday_evening_has_bucket_tokens():
    t = feature_text_v2(cand(datetime(2026, 10, 13, 21, 14), 3, "search"), NOW, TZ)
    assert t == "searched | 1 days ago [yesterday] [this week] | Tuesday October 13 9:14 pm [evening] | 3 visits [a few times]"


def test_last_week_and_frequent():
    t = feature_text_v2(cand(datetime(2026, 10, 5, 14, 3), 7), NOW, TZ)
    assert "9 days ago [last week]" in t and "Monday October 5 2:03 pm [afternoon]" in t and "7 visits [frequent]" in t


def test_months_and_night():
    t = feature_text_v2(cand(datetime(2026, 8, 18, 3, 0)), NOW, TZ)
    assert "57 days ago [2 months ago]" in t and "[night]" in t and "1 visits [once]" in t


def test_now_is_passed_in_not_read():
    c = cand(datetime(2026, 10, 13, 21, 14))
    assert feature_text_v2(c, NOW, TZ) != feature_text_v2(c, datetime(2026, 10, 20, 10, 0, tzinfo=Z), TZ)


def test_reranker_picks_format_from_config():
    c = cand(datetime(2026, 10, 13, 21, 14))
    v1 = CrossEncoderReranker("x", {"features": "text"}, model=object())
    v2 = CrossEncoderReranker("x", {"features": "text", "text_format": "v2"}, model=object())
    assert v1.page_text(c, NOW, TZ).endswith(feature_text(c, NOW, TZ))
    assert v2.page_text(c, NOW, TZ).endswith(feature_text_v2(c, NOW, TZ))


def test_v3_adds_order_facts_only_when_known():
    from dataclasses import replace

    from breadcrumbs_ml.runtime.reranker import feature_text_v3

    c = cand(datetime(2026, 10, 13, 21, 14))
    assert feature_text_v3(c, NOW, TZ) == feature_text_v2(c, NOW, TZ)
    t = feature_text_v3(replace(c, day_rank=1, latest_on_site=False), NOW, TZ)
    assert t.endswith("| entry 1 of the day [first of the day] | [not latest on site]")
    assert feature_text_v3(replace(c, day_rank=4), NOW, TZ).endswith("| entry 4 of the day")


def test_v4_marks_day_and_part_of_day_boundaries():
    from dataclasses import replace

    from breadcrumbs_ml.runtime.reranker import feature_text_v4

    c = cand(datetime(2026, 10, 13, 21, 14))  # 9:14 pm local: evening
    assert feature_text_v4(c, NOW, TZ) == feature_text_v2(c, NOW, TZ)  # no facts, no tokens
    t = feature_text_v4(replace(c, day_rank=6, day_left=0, part_rank=1, part_left=0, latest_on_site=True), NOW, TZ)
    assert t.endswith("| entry 6 of the day [last of the day] | [first of the evening] [last of the evening] | [latest on site]")
    t = feature_text_v4(replace(c, day_rank=3, day_left=2, part_rank=2, part_left=1), NOW, TZ)
    assert t.endswith("| entry 3 of the day")


def test_training_facts_match_the_backend():
    """ltr.facts (offline, from visits.jsonl) and executor.order_facts (SQLite) give the same order facts."""
    import random
    import sqlite3
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from app.executor import order_facts
    from breadcrumbs_ml.ltr.facts import Facts

    visits = Path("data/private/synth/visits.jsonl")
    db = Path("data/private/synth/history.db")
    if not (visits.exists() and db.exists()):
        import pytest

        pytest.skip("synthetic history not built")
    f, conn, z = Facts(visits), sqlite3.connect(db), ZoneInfo(TZ)
    rows = conn.execute("select id, kind, url, visit_time_ms from entries").fetchall()
    rng = random.Random(0)
    for _id, kind, url, t in rng.sample(rows, 200):
        now_ms = t + rng.choice([0, 3_600_000, 86_400_000 * 3])
        got = f.of({"visit_time_ms": t, "kind": kind, "url": url}, now_ms, z)
        want = order_facts(conn, t, url, kind, now_ms, z)
        assert got == want, (got, want)


def test_v5_adds_what_the_parser_read():
    from dataclasses import replace

    from breadcrumbs_ml.runtime.reranker import feature_text_v4, feature_text_v5

    c = cand(datetime(2026, 10, 13, 21, 14))
    assert feature_text_v5(c, NOW, TZ) == feature_text_v4(c, NOW, TZ)  # parser read nothing
    t = feature_text_v5(replace(c, in_range=True, range_rank=1, range_left=0, site_match=False), NOW, TZ)
    assert t.endswith("| [in the asked time] [first in the asked time] [last in the asked time] [not the asked site]")
    assert feature_text_v5(replace(c, in_range=False), NOW, TZ).endswith("| [outside the asked time]")


def test_compact_url_keeps_short_urls_and_trims_long_ones():
    from breadcrumbs_ml.runtime.reranker import compact_url

    assert compact_url("https://www.google.com/search?q=wgu+acceptance+rate") == "google.com/search?q=wgu+acceptance+rate"
    long = "https://www.google.com/search?aioh=3&gs_lp=" + "x" * 600 + "&q=jazz+clubs+austin&udm=50"
    assert compact_url(long) == "google.com/search?q=jazz+clubs+austin"
    page = "https://reddit.com/r/a/comments/" + "y" * 300
    assert len(compact_url(page)) == 100 and compact_url(page).startswith("reddit.com/r/a/comments/")
