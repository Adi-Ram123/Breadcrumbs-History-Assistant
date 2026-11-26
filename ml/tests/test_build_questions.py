import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from breadcrumbs_ml.training.build_questions import History, accept, make_spec, prompt_for

Z = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=Z)


def history():
    visits, t = [], NOW - timedelta(days=30)
    for i in range(120):
        t += timedelta(hours=5)
        if t > NOW - timedelta(hours=1):
            break
        if i % 4 == 0:
            visits.append({"url": f"https://www.google.com/search?q=q{i}", "title": f"q{i} - Google Search",
                           "visit_time": t.isoformat(), "query": f"q{i}", "transition": "generated", "from_url": None})
            t += timedelta(minutes=1)
        page = "https://docs.site.com/fav" if i % 7 == 0 else f"https://s{i % 5}.com/p{i}"
        visits.append({"url": page, "title": f"Page {i} about topic{i}", "visit_time": t.isoformat(), "query": None,
                       "transition": "link", "from_url": None})
    return History(visits, "America/Chicago")


def test_expected_ids_follow_rules():
    h, rng = history(), random.Random(0)
    for typ in ["topic", "topic_time", "time_only", "kind", "order", "frequency", "site", "vague"]:
        s = make_spec(rng, typ, h, NOW, [("Elsewhere", "nowhere.org/x")])
        assert s is not None and s["expected_ids"], typ
        ids = {e["id"]: e for e in h.e}
        assert all(ids[i]["ms"] <= NOW.timestamp() * 1000 for i in s["expected_ids"])
        if s["range"]:
            lo, hi = (datetime.fromisoformat(x).timestamp() * 1000 for x in s["range"])
            if typ != "order":
                assert all(lo <= ids[i]["ms"] < hi for i in s["expected_ids"])
    s = make_spec(rng, "no_answer", h, NOW, [("Elsewhere", "nowhere.org/x")])
    assert s["expected_ids"] == [] and "Elsewhere" in prompt_for(s)


def test_accept_rules():
    assert not accept({"type": "vague", "title": "Best Ramen Recipe"}, "that ramen thing I saw?")
    assert accept({"type": "vague", "title": "Best Ramen Recipe"}, "that japanese noodle soup guide?")
    assert not accept({"type": "topic_time", "phrase": "yesterday"}, "the flight deal last week?")


def test_accept_rejects_statements_and_assistant_as_visitor():
    from breadcrumbs_ml.training.build_questions import accept
    s = {"type": "topic", "title": "Appliance classes"}
    assert accept(s, "Can you find the appliance classes page again?")
    assert not accept(s, "You've been looking at the Appliance classes page quite frequently.")
    assert not accept(s, "Which page did you open about appliances?")


def test_accept_topic_time_needs_topic_and_site_needs_site():
    from breadcrumbs_ml.training.build_questions import accept
    tt = {"type": "topic_time", "title": "Aortic bifurcation", "phrase": "yesterday"}
    assert accept(tt, "Where's the aortic bifurcation page I read yesterday?")
    assert not accept(tt, "Can you show me the page again, I saw it yesterday?")
    site = {"type": "site", "title": "Directions", "site": "www.mapquest.com"}
    assert accept(site, "Can you find that directions page on MapQuest?")
    assert not accept(site, "How long ago did I last visit this page?")


def test_accept_frequency_must_say_often():
    from breadcrumbs_ml.training.build_questions import accept
    s = {"type": "frequency", "title": "Appliance classes"}
    assert accept(s, "Which appliance page do I keep going back to?")
    assert not accept(s, "Where is the appliance page?")
