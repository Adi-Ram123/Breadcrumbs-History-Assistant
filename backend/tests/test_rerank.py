from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeEmbedder, FakeReranker

from app.db.connection import connect, init_db
from app.executor import execute
from app.index.store import upsert_entries
from app.ports import Reranker
from app.schemas.ingest import IngestEntry
from app.schemas.intent import Intent, TimeRange

CST = timezone(timedelta(hours=-6))
TZ = "America/Chicago"
T0 = datetime(2026, 11, 2, 9, 0, tzinfo=CST)
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=CST)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "x.db")
    init_db(c, dim=8)
    return c


def visit(url, title, at):
    return IngestEntry(kind="visit", url=url, title=title, visit_time=at, source="seed")


def search(q, at):
    return IngestEntry(kind="search", url=f"https://www.google.com/search?q={q}", query=q, visit_time=at, source="seed")


def test_fake_reranker_satisfies_port():
    assert isinstance(FakeReranker(), Reranker)


def test_reranker_orders_results(conn):
    a, b = upsert_entries(
        conn, [visit("https://a.com", "pasta recipe", T0), visit("https://b.com", "pasta carbonara recipe", T0)], FakeEmbedder()
    )
    rr = FakeReranker()
    intent = Intent(kind="any", topic="carbonara recipe", order="relevance")
    results = execute(conn, intent, FakeEmbedder(), TZ, reranker=rr, now=NOW, question="carbonara recipe")
    assert [r.id for r in results][0] == b
    assert results[0].score == max(r.score for r in results)
    assert rr.calls[0][2] == NOW and rr.calls[0][3] == TZ


def test_pool_is_top_k_plus_recent(conn):
    entries = [visit(f"https://a.com/{i}", f"guitar lesson {i}", T0 + timedelta(minutes=i)) for i in range(6)]
    entries.append(visit("https://z.com", "zzz unrelated newest", T0 + timedelta(days=1)))
    ids = upsert_entries(conn, entries, FakeEmbedder())
    rr = FakeReranker()
    execute(
        conn, Intent(kind="any", order="relevance", topic="guitar lesson"), FakeEmbedder(), TZ, reranker=rr, now=NOW, rerank_k=2, rerank_recent=1
    )
    pool = {c.id for c in rr.calls[0][1]}
    assert ids[-1] in pool  # newest entry always joins
    assert len(pool) <= 3  # 2 by meaning + 1 newest, which may overlap
    rr2 = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic="guitar lesson"), FakeEmbedder(), TZ, reranker=rr2, now=NOW, rerank_k=2, rerank_recent=0)
    assert len(rr2.calls[0][1]) == 2


def test_parsed_range_is_soft_with_a_reranker_and_exact_without_a_topic(conn):
    """With a topic and a reranker, an entry outside the parsed range stays a candidate, marked in_range=False
    (a misread phrase cannot remove the answer); without a topic the range is an exact filter."""
    inside, outside = upsert_entries(
        conn, [visit("https://a.com/1", "jazz", T0), visit("https://a.com/2", "jazz", T0 + timedelta(days=1))], FakeEmbedder()
    )
    tr = TimeRange(start=T0, end=T0 + timedelta(days=1))
    rr = FakeReranker()
    results = execute(conn, Intent(kind="any", order="relevance", topic="jazz", time_range=tr), FakeEmbedder(), TZ, reranker=rr, now=NOW)
    assert {r.id for r in results} == {inside, outside}
    by_id = {c.id: c for c in rr.calls[0][1]}
    assert by_id[inside].in_range is True and by_id[outside].in_range is False
    assert (by_id[inside].range_rank, by_id[inside].range_left) == (1, 0) and by_id[outside].range_rank is None
    exact = execute(conn, Intent(kind="any", order="recent", time_range=tr), FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW)
    assert [r.id for r in exact] == [inside]


def test_history_facts(conn):
    s, v1, v2 = upsert_entries(
        conn,
        [
            search("jazz clubs", T0),
            visit("https://jazz.com", "jazz clubs", T0 + timedelta(minutes=2)),
            visit("https://jazz.com", "jazz clubs", T0 + timedelta(days=2)),
        ],
        FakeEmbedder(),
    )
    rr = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic="jazz"), FakeEmbedder(), TZ, reranker=rr, now=NOW)
    by_id = {c.id: c for c in rr.calls[0][1]}
    assert by_id[v1].from_search and not by_id[v2].from_search
    assert by_id[v1].visit_count == 2
    assert by_id[s].visit_count == 1 and by_id[s].kind == "search"


def test_reranker_needs_now(conn):
    upsert_entries(conn, [visit("https://a.com", "x", T0)], FakeEmbedder())
    with pytest.raises(ValueError):
        execute(conn, Intent(kind="any", order="relevance", topic="x"), FakeEmbedder(), TZ, reranker=FakeReranker())


def test_query_prompt_used_for_question(conn):
    upsert_entries(conn, [visit("https://a.com", "x", T0)], FakeEmbedder())

    class QueryEmbedder(FakeEmbedder):
        def __init__(self):
            super().__init__()
            self.queries = []

        def embed_query(self, texts):
            self.queries.append(texts)
            return self.embed(texts)

    e = QueryEmbedder()
    execute(conn, Intent(kind="any", order="relevance", topic="x"), e, TZ)
    assert e.queries == [["x"]]


def test_entries_after_now_are_ignored(conn):
    before, after = upsert_entries(
        conn, [visit("https://a.com/1", "jazz", T0), visit("https://a.com/2", "jazz", NOW + timedelta(hours=1))], FakeEmbedder()
    )
    results = execute(conn, Intent(kind="any", order="relevance", topic="jazz"), FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW)
    assert [r.id for r in results] == [before]


def test_time_coverage_adds_newest_per_day(conn):
    """Generic coverage: `per_day` entries spread through each of the last `days` local days join the pool."""
    old = [visit(f"https://site.org/{i}", f"old page {i}", T0 - timedelta(days=1, minutes=i)) for i in range(5)]
    far = [visit("https://far.org", "far page", T0 - timedelta(days=9))]
    noise = [visit(f"https://n.com/{i}", f"guitar lesson {i}", T0 + timedelta(minutes=i)) for i in range(5)]
    ids = upsert_entries(conn, old + far + noise, FakeEmbedder())
    intent = Intent(kind="any", order="relevance", topic="guitar lesson")
    rr = FakeReranker()
    execute(conn, intent, FakeEmbedder(), TZ, reranker=rr, now=NOW, rerank_k=2, rerank_recent=1)
    assert not set(ids[:5]) & {c.id for c in rr.calls[0][1]}
    rr2 = FakeReranker()
    results = execute(conn, intent, FakeEmbedder(), TZ, reranker=rr2, now=NOW, rerank_k=2, rerank_recent=1,
                      rerank_cover_days=7, rerank_cover_per_day=3)
    pool = [c.id for c in rr2.calls[0][1]]
    assert {ids[0], ids[2], ids[4]} <= set(pool)  # spread through the day: newest, middle, earliest
    assert not {ids[1], ids[3]} & set(pool)
    assert ids[5] not in pool  # 12 days back is outside the 7 covered days
    rr3 = FakeReranker()
    execute(conn, intent, FakeEmbedder(), TZ, reranker=rr3, now=NOW, rerank_k=2, rerank_recent=1,
            rerank_cover_days=2, rerank_cover_per_day=1, rerank_cover_far_days=14, rerank_cover_far_per_day=2)
    assert len(set(pool)) == len(pool) and len(results) == len(pool)
    far = {c.id for c in rr3.calls[0][1]}
    assert {ids[4], ids[5]} <= far  # the far tier: day 4 keeps its first and last; day 12 its only entry


def test_order_facts(conn):
    """Day rank counts entries on the same local day up to the candidate; latest_on_site is about later visits."""
    early, mid, other, later_day = upsert_entries(
        conn,
        [
            visit("https://www.space.com/a", "mars facts", T0),
            visit("https://space.com/b", "venus facts", T0 + timedelta(hours=2)),
            visit("https://other.com/c", "moon facts", T0 + timedelta(hours=3)),
            visit("https://space.com/d", "space news", T0 + timedelta(days=1)),
        ],
        FakeEmbedder(),
    )
    rr = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic="facts"), FakeEmbedder(), TZ, reranker=rr,
            now=T0 + timedelta(hours=5))  # before the later_day visit exists
    by_id = {c.id: c for c in rr.calls[0][1]}
    assert later_day not in by_id
    assert (by_id[early].day_rank, by_id[mid].day_rank, by_id[other].day_rank) == (1, 2, 3)
    assert by_id[early].latest_on_site is False  # space.com/b came later (www. is the same site)
    assert by_id[mid].latest_on_site is True and by_id[other].latest_on_site is True
    assert (by_id[early].day_left, by_id[mid].day_left, by_id[other].day_left) == (2, 1, 0)
    rr2 = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic="facts"), FakeEmbedder(), TZ, reranker=rr2, now=NOW)
    by_id = {c.id: c for c in rr2.calls[0][1]}
    assert by_id[mid].latest_on_site is False and by_id[later_day].day_rank == 1


def test_part_of_day_facts(conn):
    """part_rank / part_left count entries in the candidate's own part of the day, up to now."""
    from app.ports import part_bounds

    assert [part_bounds(h) for h in (0, 4, 5, 11, 12, 17, 18, 23)] == [
        (0, 5), (0, 5), (5, 12), (5, 12), (12, 18), (12, 18), (18, 24), (18, 24)]
    day = T0.astimezone(ZoneInfo(TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
    ids = upsert_entries(
        conn,
        [visit(f"https://s{i}.com/x", "tea notes", day + timedelta(hours=h)) for i, h in enumerate((6, 9, 13, 19, 21))],
        FakeEmbedder(),
    )
    rr = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic="tea"), FakeEmbedder(), TZ, reranker=rr,
            now=day + timedelta(hours=20))  # the 21:00 entry does not exist yet
    by_id = {c.id: c for c in rr.calls[0][1]}
    got = [(by_id[i].part_rank, by_id[i].part_left) for i in ids[:4]]
    assert got == [(1, 1), (2, 0), (1, 0), (1, 0)]  # morning 6,9; afternoon 13; evening 19 (21 is after now)
    assert by_id[ids[3]].day_left == 0


def test_host_expansion_adds_the_newest_visits_of_matching_sites(conn):
    """The newest page of a site named in the question joins the pool even when it does not match by meaning."""
    from app.executor import host_similarity

    assert host_similarity("the last page on drugs.com", "drugs.com") == 1.0
    assert host_similarity("the last page on drugs.com", "weather.gov") < 0.5
    pages = [visit("https://drugs.com/a", "aspirin dosage", T0 - timedelta(days=5)),
             visit("https://drugs.com/b", "volcano facts", T0)]  # newest on the site, unrelated words
    noise = [visit(f"https://n.com/{i}", f"aspirin dosage {i}", T0 - timedelta(days=3, minutes=i)) for i in range(4)]
    ids = upsert_entries(conn, pages + noise, FakeEmbedder())
    intent = Intent(kind="any", order="relevance", topic="aspirin dosage")
    rr = FakeReranker()
    execute(conn, intent, FakeEmbedder(), TZ, reranker=rr, now=NOW, question="last page on drugs.com about aspirin",
            rerank_k=1, rerank_recent=0)
    assert ids[1] not in {c.id for c in rr.calls[0][1]}
    rr2 = FakeReranker()
    execute(conn, intent, FakeEmbedder(), TZ, reranker=rr2, now=NOW, question="last page on drugs.com about aspirin",
            rerank_k=1, rerank_recent=0, rerank_host_top=1, rerank_host_per=1)
    assert ids[1] in {c.id for c in rr2.calls[0][1]}



def _counts(conn, topic):
    rr = FakeReranker()
    execute(conn, Intent(kind="any", order="relevance", topic=topic), FakeEmbedder(), TZ, reranker=rr, now=NOW, rerank_k=50)
    return {c.id: c.visit_count for c in rr.calls[0][1]}


def test_visit_count_counts_runs_not_raw_entries(conn):
    # Repeats of the same search or page with every gap under RUN_GAP_MS are one visit; the run may chain
    # past RUN_GAP_MS in total. A repeat a day later is a second visit.
    burst = [search("pasta recipe", T0 + timedelta(seconds=i)) for i in range(8)]
    burst += [search("pasta recipe", T0 + timedelta(minutes=9, seconds=i)) for i in range(5)]
    burst += [search("pasta recipe", T0 + timedelta(minutes=18))]
    later = [search("pasta recipe", T0 + timedelta(days=1))]
    page = [visit("https://a.com", "a", T0 + timedelta(seconds=i)) for i in range(4)]
    page += [visit("https://a.com", "a", T0 + timedelta(days=1, hours=i)) for i in range(2)]
    ids = upsert_entries(conn, burst + later + page, FakeEmbedder())
    counts = _counts(conn, "pasta")
    assert {counts[i] for i in ids[: len(burst) + 1] if i in counts} == {2}
    assert {counts[i] for i in ids[len(burst) + 1:] if i in counts} == {3}


def test_run_gap_boundary(conn):
    from app.executor import RUN_GAP_MS

    gap = timedelta(milliseconds=RUN_GAP_MS)
    a = upsert_entries(conn, [search("joined", T0), search("joined", T0 + gap - timedelta(milliseconds=1))], FakeEmbedder())
    b = upsert_entries(conn, [search("split", T0), search("split", T0 + gap)], FakeEmbedder())
    counts = _counts(conn, "joined split")
    assert counts[a[0]] == 1 and counts[b[0]] == 2


def test_results_collapse_runs_of_the_same_search(conn):
    burst = [search("pasta recipe", T0 + timedelta(seconds=i)) for i in range(12)]
    other = [search(f"pasta recipe {i}", T0 + timedelta(seconds=i)) for i in range(3)]  # same moment, other queries
    later = search("pasta recipe", T0 + timedelta(days=1))
    ids = upsert_entries(conn, burst + other + [later], FakeEmbedder())
    results = execute(conn, Intent(kind="any", order="relevance", topic="pasta recipe"), FakeEmbedder(), TZ,
                      reranker=FakeReranker(), now=NOW, rerank_k=50)
    got = [r.id for r in results]
    assert len(set(got) & set(ids[:12])) == 1  # the burst is one row
    assert ids[-1] in got  # a run a day later is its own row
    assert set(ids[12:15]) <= set(got)  # different queries at the same moment are never merged
    assert len(got) == 5


class _JudgingReranker(FakeReranker):
    """FakeReranker that marks candidates whose title contains 'junk' as not relevant (None)."""

    def score(self, question, candidates, now, tz):
        base = super().score(question, candidates, now, tz)
        return [None if "junk" in c.title else s for c, s in zip(candidates, base)]


def test_candidates_the_reranker_marks_unrelated_are_dropped(conn):
    good, junk = upsert_entries(conn, [visit("https://a.com", "jazz", T0), visit("https://b.com", "jazz junk", T0)], FakeEmbedder())
    results = execute(conn, Intent(kind="any", order="relevance", topic="jazz"), FakeEmbedder(), TZ,
                      reranker=_JudgingReranker(), now=NOW)
    assert [r.id for r in results] == [good]


def test_nothing_relevant_means_no_results(conn):
    upsert_entries(conn, [visit("https://b.com", "junk", T0)], FakeEmbedder())
    results = execute(conn, Intent(kind="any", order="relevance", topic="jazz"), FakeEmbedder(), TZ,
                      reranker=_JudgingReranker(), now=NOW)
    assert results == []


def test_site_filter_is_exact_and_empty_when_the_site_was_never_visited(conn):
    a, b, c = upsert_entries(conn, [visit("https://www.reddit.com/r/x/1", "houses", T0),
                                    visit("https://old.reddit.com/r/y/2", "spotify guide", T0 + timedelta(hours=1)),
                                    visit("https://claude.ai/new", "New session", T0 + timedelta(hours=2))], FakeEmbedder())
    got = execute(conn, Intent(kind="visit", site="reddit.com", order="recent"), FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW)
    assert [r.id for r in got] == [b, a]
    assert execute(conn, Intent(kind="any", site="amazon.", order="recent"), FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW) == []
    rr = FakeReranker()  # with a topic the site is a fact, not a filter
    execute(conn, Intent(kind="search", site="reddit.com", topic="houses"), FakeEmbedder(), TZ, reranker=rr, now=NOW)
    by_id = {c.id: c for c in rr.calls[0][1]}
    assert by_id[a].site_match is True and by_id[c].site_match is False and by_id[a].kind_match is False


def test_oldest_and_frequent_orders(conn):
    ids = upsert_entries(conn, [visit("https://a.com/x", "x", T0), visit("https://b.com/y", "y", T0 + timedelta(hours=1)),
                                visit("https://b.com/y", "y", T0 + timedelta(hours=3)), visit("https://c.com/z", "z", T0 + timedelta(hours=5))],
                         FakeEmbedder())
    oldest = execute(conn, Intent(kind="visit", order="oldest"), FakeEmbedder(), TZ, now=NOW)
    assert [r.id for r in oldest] == [ids[0], ids[1], ids[2], ids[3]]
    freq = execute(conn, Intent(kind="visit", order="frequent"), FakeEmbedder(), TZ, now=NOW)
    assert [r.id for r in freq][0] in (ids[1], ids[2]) and len(freq) == 3  # one row per page, most visited first


def test_first_stage_reads_the_whole_question(conn):
    upsert_entries(conn, [visit("https://a.com", "x", T0)], FakeEmbedder())
    seen = []

    class Spy(FakeEmbedder):
        def embed(self, texts):
            seen.extend(texts)
            return super().embed(texts)

    execute(conn, Intent(kind="any", topic="episode"), Spy(), TZ, reranker=FakeReranker(), now=NOW,
            question="what was the last episode I watched")
    assert "what was the last episode I watched" in seen[-1]


def test_exact_filter_with_no_match_falls_back_to_the_reranker(conn):
    """A parse whose exact filters match nothing (e.g. a misread site) goes to the reranker with the whole question."""
    (a,) = upsert_entries(conn, [visit("https://www.reddit.com/r/x/1", "houses", T0)], FakeEmbedder())
    got = execute(conn, Intent(kind="any", site="amazon.", order="recent"), FakeEmbedder(), TZ, reranker=FakeReranker(),
                  now=NOW, question="last amazon page")
    assert [r.id for r in got] == [a]
    assert execute(conn, Intent(kind="any", site="amazon.", order="recent"), FakeEmbedder(), TZ, now=NOW) == []


def test_an_empty_asked_time_range_is_no_match_not_a_guess_from_other_days(conn):
    """'What did I search 2 days ago?' with nothing that day used to rank the whole history and answer about another
    day. A time range with no entries at all cannot hold the answer, with or without a topic."""
    upsert_entries(conn, [visit("https://a.com/1", "jazz", T0), search("jazz", T0)], FakeEmbedder())
    empty_day = TimeRange(start=T0 + timedelta(days=1), end=T0 + timedelta(days=2))
    no_topic = Intent(kind="search", time_range=empty_day, order="recent")
    assert execute(conn, no_topic, FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW,
                   question="what did I search 2 days ago") == []
    with_topic = Intent(kind="any", time_range=empty_day, topic="jazz", order="relevance")
    assert execute(conn, with_topic, FakeEmbedder(), TZ, reranker=FakeReranker(), now=NOW, question="jazz 2 days ago") == []
