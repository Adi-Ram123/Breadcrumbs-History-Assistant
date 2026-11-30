from datetime import datetime, timedelta, timezone

import pytest
from fakes import FakeEmbedder

from app.db.connection import connect, init_db
from app.executor import execute
from app.index.store import upsert_entries
from app.schemas.ingest import IngestEntry
from app.schemas.intent import Intent, TimeRange

CST = timezone(timedelta(hours=-6))
TZ = "America/Chicago"
DAY_START = datetime(2026, 11, 2, 0, 0, tzinfo=CST)
DAY_END = datetime(2026, 11, 3, 0, 0, tzinfo=CST)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "x.db")
    init_db(c, dim=8)
    return c


def visit(url, title, at):
    return IngestEntry(kind="visit", url=url, title=title, visit_time=at, source="seed")


def search(q, at):
    return IngestEntry(kind="search", url=f"https://www.google.com/search?q={q}", query=q, visit_time=at, source="seed")


def test_range_end_is_exclusive(conn):
    at_start, at_end = upsert_entries(
        conn,
        [visit("https://a.com/1", "start", DAY_START), visit("https://a.com/2", "end", DAY_END)],
        FakeEmbedder(),
    )
    intent = Intent(kind="any", time_range=TimeRange(start=DAY_START, end=DAY_END), order="recent")
    ids = [r.id for r in execute(conn, intent, FakeEmbedder(), TZ)]
    assert ids == [at_start]


def test_kind_search_excludes_visits(conn):
    s, _ = upsert_entries(
        conn, [search("cheap flights", DAY_START), visit("https://a.com", "flights", DAY_START)], FakeEmbedder()
    )
    results = execute(conn, Intent(kind="search", order="recent"), FakeEmbedder(), TZ)
    assert [r.id for r in results] == [s]
    assert results[0].query == "cheap flights"


def test_recent_order_and_limit(conn):
    _, newer = upsert_entries(
        conn,
        [visit("https://a.com/old", "old", DAY_START), visit("https://a.com/new", "new", DAY_START + timedelta(hours=5))],
        FakeEmbedder(),
    )
    results = execute(conn, Intent(kind="visit", order="recent", limit=1), FakeEmbedder(), TZ)
    assert [r.id for r in results] == [newer]
    assert results[0].visit_time.utcoffset() == timedelta(hours=-6)


def test_topic_filters_unrelated(conn):
    ramen, _ = upsert_entries(
        conn,
        [visit("https://example.com/ramen", "Ramen recipes", DAY_START), visit("https://irs.gov/forms", "Tax forms", DAY_START)],
        FakeEmbedder(),
    )
    results = execute(conn, Intent(kind="any", topic="ramen recipes", order="relevance"), FakeEmbedder(), TZ)
    assert [r.id for r in results] == [ramen]
    assert results[0].score > 0.3


def test_empty_db_returns_empty(conn):
    assert execute(conn, Intent(kind="any", topic="anything"), FakeEmbedder(), TZ) == []


def test_recent_order_collapses_runs_of_the_same_page(tmp_path):
    from datetime import datetime, timedelta, timezone

    from fakes import FakeEmbedder

    from app.db.connection import connect, init_db
    from app.executor import execute
    from app.index.store import upsert_entries
    from app.schemas.ingest import IngestEntry
    from app.schemas.intent import Intent

    c = connect(tmp_path / "runs.db")
    init_db(c, dim=8)
    t0 = datetime(2026, 11, 2, 9, 0, tzinfo=timezone(timedelta(hours=-6)))
    ents = [IngestEntry(kind="visit", url="https://a.com/x", title="x", visit_time=t0 + timedelta(seconds=i), source="seed")
            for i in range(5)]
    ents.append(IngestEntry(kind="visit", url="https://b.com", title="b", visit_time=t0 - timedelta(hours=1), source="seed"))
    ids = upsert_entries(c, ents, FakeEmbedder())
    results = execute(c, Intent(kind="visit", order="recent"), FakeEmbedder(), "America/Chicago")
    assert [r.id for r in results] == [ids[4], ids[5]]  # newest of the run, then the other page


def test_site_matches_whole_domains_not_substrings(conn):
    t = DAY_START + timedelta(hours=9)
    urls = ["https://x.com/a", "https://www.dropbox.com/b", "https://box.com/c",  # "x.com" must match only the first
            "https://old.reddit.com/r/x", "https://notreddit.com/d",  # "reddit.com": subdomains yes, lookalikes no
            "https://www.amazon.co.uk/e", "https://notamazon.com/f"]  # "amazon." (any TLD): label boundary only
    upsert_entries(conn, [visit(u, u, t + timedelta(minutes=20 * i)) for i, u in enumerate(urls)], FakeEmbedder())
    hits = lambda site: sorted(r.url for r in execute(conn, Intent(kind="visit", site=site, order="recent"), FakeEmbedder(), TZ))  # noqa: E731
    assert hits("x.com") == ["https://x.com/a"]
    assert hits("reddit.com") == ["https://old.reddit.com/r/x"]
    assert hits("amazon.") == ["https://www.amazon.co.uk/e"]
