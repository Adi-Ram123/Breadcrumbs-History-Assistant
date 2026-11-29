from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.ports import Parser
from breadcrumbs_ml.runtime.parser_rules import RulesParser

TZ = "America/Chicago"
Z = ZoneInfo(TZ)
NOW = datetime(2026, 11, 3, 10, 0, tzinfo=Z)  # Tuesday; the time-rules worked-example now
SAT = datetime(2026, 11, 28, 10, 45, tzinfo=Z)  # a Saturday


def parse(q, now=NOW):
    return RulesParser().parse(q, now, TZ)


def rng(i):
    return (i.time_range.start.astimezone(Z), i.time_range.end.astimezone(Z)) if i.time_range else None


def d(*a):
    return datetime(*a, tzinfo=Z)


def test_is_a_parser():
    assert isinstance(RulesParser(), Parser)


@pytest.mark.parametrize(
    "q, start, end",
    [
        ("what did I search today", d(2026, 11, 3), d(2026, 11, 4)),
        ("what did I search yesterday", d(2026, 11, 2), d(2026, 11, 3)),
        ("pages from 2 days ago", d(2026, 11, 1), d(2026, 11, 2)),  # DST day: 25 hours
        ("what did I open three days ago", d(2026, 10, 31), d(2026, 11, 1)),
        ("what did I read last week", d(2026, 10, 26), d(2026, 11, 2)),
        ("what did I search this week", d(2026, 11, 2), NOW),
        ("searches in the last 7 days", d(2026, 10, 27), NOW),
        ("what did I look at last night", d(2026, 11, 2, 18), d(2026, 11, 3, 5)),
        ("what did I watch last month", d(2026, 10, 1), d(2026, 11, 1)),
        ("what did I search this morning", d(2026, 11, 3, 5), NOW),
        ("pages I opened yesterday afternoon", d(2026, 11, 2, 12), d(2026, 11, 2, 18)),
        ("what did I search on Friday", d(2026, 10, 30), d(2026, 10, 31)),
        ("what did I search on Monday", d(2026, 11, 2), d(2026, 11, 3)),  # yesterday's weekday
        ("what did I search on Tuesday", d(2026, 11, 3), d(2026, 11, 4)),  # today's weekday is today
        ("what did I search last Tuesday", d(2026, 10, 27), d(2026, 10, 28)),
        ("what was I doing Sunday night", d(2026, 11, 1, 18), d(2026, 11, 2, 5)),
        ("what did I search Saturday afternoon about wallpapers", d(2026, 10, 31, 12), d(2026, 10, 31, 18)),
        ("first video I watched on Oct 20", d(2026, 10, 20), d(2026, 10, 21)),
        ("what did I open on October 20th", d(2026, 10, 20), d(2026, 10, 21)),
        ("what did I open on 10/20", d(2026, 10, 20), d(2026, 10, 21)),
        ("what did I read in September", d(2026, 9, 1), d(2026, 10, 1)),
        ("what did I search two weeks ago", d(2026, 10, 19), d(2026, 10, 26)),
    ],
)
def test_time_phrases_follow_time_rules(q, start, end):
    assert rng(parse(q)) == (start, end)


def test_a_date_later_this_year_means_last_year():
    assert rng(parse("what did I open on Dec 5")) == (d(2025, 12, 5), d(2025, 12, 6))


def test_no_time_phrase_means_no_range():
    assert parse("the github page for the hazel wallpaper app").time_range is None


@pytest.mark.parametrize(
    "q, kind",
    [
        ("what did I search about spotify", "search"),
        ("what did I google about ffmpeg", "search"),
        ("what did I look up yesterday", "search"),
        ("last page I opened on Tuesday", "visit"),
        ("which youtube video did I watch the most", "visit"),
        ("the github page for the hazel wallpaper app", "visit"),
        ("what was I doing Sunday night", "any"),
        ("what was the last Google Doc I opened", "visit"),  # "Google Doc" is a site, not a search
    ],
)
def test_kind(q, kind):
    assert parse(q).kind == kind


@pytest.mark.parametrize(
    "q, site",
    [
        ("what was the last reddit page I visited", "reddit.com"),
        ("what did I read on reddit about downloading youtube videos", "reddit.com"),
        ("last thing I opened on Canvas", "instructure.com"),
        ("what was the last Google Doc I opened", "docs.google.com"),
        ("first youtube video I watched on Nov 20", "youtube.com"),
        ("what did I buy on amazon", "amazon."),
        ("what did I read on nytimes.com yesterday", "nytimes.com"),
        ("what did I google about ffmpeg", None),
        ("how do I convert video to mp4", None),
        # a bare "video" with nothing else to go on means YouTube; a named site or a topic wins
        ("what was the last video I watched", "youtube.com"),
        ("first video I watched on Oct 20", "youtube.com"),
        ("last netflix video I watched", "netflix.com"),
        ("what was the last video game page I opened", None),
    ],
)
def test_site(q, site):
    assert parse(q).site == site


@pytest.mark.parametrize(
    "q, order, topic",
    [
        ("what was the last reddit page I visited", "recent", None),
        ("first thing I searched today", "oldest", None),
        ("what was the last thing I searched yesterday", "recent", None),
        ("which youtube video did I watch the most", "frequent", None),
        ("which Claude chat did I keep going back to", "frequent", "chat"),
        ("what did I search on Monday", "relevance", None),
        # a topic is left: the reranker ranks within the filters and reads "last" itself
        ("what was the last episode I watched", "relevance", "episode"),
        ("what did I search Saturday afternoon about wallpapers", "relevance", "wallpapers"),
        ("what did I read on reddit about downloading youtube videos", "relevance", "downloading youtube videos"),
        ("the RAG lecture slides from my NLP class", "relevance", "rag lecture slides nlp class"),
    ],
)
def test_order_and_topic(q, order, topic):
    i = parse(q)
    assert (i.order, i.topic) == (order, topic)


def test_site_name_is_not_left_in_the_topic():
    i = parse("what did I read on reddit about downloading youtube videos")
    assert i.site == "reddit.com" and "reddit" not in i.topic


def test_never_reads_the_clock():
    a = parse("what did I search yesterday", NOW)
    b = parse("what did I search yesterday", SAT)
    assert rng(a) != rng(b)
    assert rng(b) == (d(2026, 11, 27), d(2026, 11, 28))


def test_unparsed_question_keeps_old_behavior():
    i = parse("did I look up flights to paris")
    assert i.kind == "search" and i.time_range is None and i.topic == "flights paris" and i.order == "relevance"


def test_todays_weekday_with_a_part_not_started_yet_means_last_week():
    # Saturday 10:45: "Saturday afternoon" has not happened today, so it is last Saturday's
    assert rng(parse("what did I search Saturday afternoon about wallpapers", SAT)) == (d(2026, 11, 21, 12), d(2026, 11, 21, 18))
    assert rng(parse("what did I search Saturday morning", SAT)) == (d(2026, 11, 28, 5), d(2026, 11, 28, 12))


def test_show_is_a_topic_word_but_show_me_is_filler():
    assert parse("what was the last show I watched").topic == "show"
    assert parse("show me the pages about sourdough").topic == "sourdough"
