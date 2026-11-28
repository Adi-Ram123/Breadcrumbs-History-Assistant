"""Held-out stress set: natural time windows, the writer checks, and the time-only metrics."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from breadcrumbs_ml.eval.app_eval import bootstrap_ci, metrics, window_metrics
from breadcrumbs_ml.training.build_questions import stress_accept, typo
from breadcrumbs_ml.training.stress_phrases import stress_phrases

TZ = "America/Chicago"
Z = ZoneInfo(TZ)


def by_key(now):
    return {p.key: p for p in stress_phrases(now, TZ)}


def local(p):
    return p.start.astimezone(Z), p.end.astimezone(Z)


def test_windows_on_a_thursday_afternoon():
    ps = by_key(datetime(2026, 11, 26, 15, 0, tzinfo=Z))  # Thursday
    assert local(ps["night_before_last"]) == (datetime(2026, 11, 24, 18, tzinfo=Z), datetime(2026, 11, 25, 5, tzinfo=Z))
    assert local(ps["weekend"]) == (datetime(2026, 11, 21, tzinfo=Z), datetime(2026, 11, 23, tzinfo=Z))
    assert local(ps["couple_days_back"]) == (datetime(2026, 11, 23, tzinfo=Z), datetime(2026, 11, 25, tzinfo=Z))
    assert local(ps["week_before_last"]) == (datetime(2026, 11, 9, tzinfo=Z), datetime(2026, 11, 16, tzinfo=Z))
    assert local(ps["tuesday_after_lunch"]) == (datetime(2026, 11, 24, 12, tzinfo=Z), datetime(2026, 11, 24, 15, tzinfo=Z))
    assert local(ps["monday_evening"]) == (datetime(2026, 11, 23, 18, tzinfo=Z), datetime(2026, 11, 24, tzinfo=Z))
    assert "earlier_today" in ps


def test_weekend_on_a_sunday_is_the_one_before():
    ps = by_key(datetime(2026, 11, 22, 10, 0, tzinfo=Z))  # Sunday morning
    assert local(ps["weekend"]) == (datetime(2026, 11, 14, tzinfo=Z), datetime(2026, 11, 16, tzinfo=Z))
    assert "earlier_today" not in ps  # only after noon


def test_dst_day_evening_ends_at_local_midnight():
    ps = by_key(datetime(2026, 11, 5, 9, 0, tzinfo=Z))  # Nov 1 2026 is the DST change (Sunday)
    assert local(ps["sunday_evening"])[1] == datetime(2026, 11, 2, tzinfo=Z)


SPEC = {"type": "time_only", "cue": r"night|\btue", "hint_site": None, "stress": True, "phrase_key": "tuesday_evening",
        "meaning": "Tuesday evening"}


@pytest.mark.parametrize("q, ok", [
    ("what was i looking at the night before last?", True),
    ("what did i open 2 days ago?", False),  # a fixed dev phrase
    ("what did i look at last night?", False),
    ("what was i reading?", False),  # no time cue
    ("I read stuff tuesday night.", False),  # a statement
])
def test_stress_accept(q, ok):
    assert stress_accept(SPEC, q) is ok


def test_stress_accept_needs_the_hinted_site_and_order_word():
    assert not stress_accept({**SPEC, "hint_site": "en.wikipedia.org"}, "what did i open tuesday night?")
    assert stress_accept({**SPEC, "hint_site": "en.wikipedia.org"}, "what did i open on wikipedia tuesday night?")
    order = {**SPEC, "type": "order", "order": "first"}
    assert stress_accept(order, "what's the earliest thing i opened tuesday night?")
    assert not stress_accept(order, "what's the latest thing i opened tuesday night?")


def test_typo_swaps_two_letters_in_one_word():
    import random
    q = "what was i reading tuesday night"
    t = typo(random.Random(1), q)
    assert t != q and sorted(t) == sorted(q) and len(t.split()) == len(q.split())


def test_window_metrics():
    r = {"expected": ["a"], "window": ["a", "b", "c", "d"]}
    m = window_metrics(["b", "x", "a"], r)
    assert m["in_window_P@10"] == pytest.approx(2 / 3)
    assert m["window_R@10"] == pytest.approx(2 / 4)
    assert m["chance_R@1"] == pytest.approx(1 / 4)
    assert window_metrics([], r)["in_window_P@10"] == 0.0
    assert window_metrics(["a"], {"expected": ["a", "b"]})["chance_R@1"] == 1.0  # no window: E is the window


def test_bootstrap_ci_brackets_the_mean():
    lo, hi = bootstrap_ci([1, 0, 1, 1, 0, 1, 0, 1, 1, 1])
    assert lo < 0.7 < hi and 0 <= lo and hi <= 1
    assert bootstrap_ci([1, 1, 1]) == [1.0, 1.0]


def test_metrics_reports_cis_and_time_only_extras():
    rec = {"type": "time_only", "expected": ["a"], "window": ["a", "b"], "ids": ["b", "a"], "times": [],
           "top_score": 1.0, "range": None, "fs_rank": 0, "in_pool": True, "ms": 1.0}
    m = metrics([rec, {**rec, "ids": ["a"]}], None, 50)["time_only"]
    assert m["R@1"] == 0.5 and len(m["R@1_ci"]) == 2
    assert m["chance_R@1"] == 0.5 and m["in_window_P@10"] == 1.0 and m["window_R@10"] == 0.75


@pytest.mark.parametrize("key, meaning, q, ok", [
    ("wednesday_evening", "Wednesday evening", "where's the first page i opened wednesday evening?", True),
    ("wednesday_evening", "Wednesday evening", "where's the first page i opened on my laptop today, wednesday evening?", False),
    ("wednesday_evening", "Wednesday evening", "what did i open first on tuesday or wednesday evening?", False),
    ("saturday_evening", "Saturday evening", "what was i reading saturday evening about 2 hours ago?", False),
    ("week_before_last", "the week before last", "what did i open first the week before the 4th of july?", False),
    ("weekend", "over the weekend", "what did i open first on sunday, over the weekend?", True),
    ("night_before_last", "the night before last (Monday night)", "what did i open first monday night?", True),
    ("couple_days_back", "a couple of days ago", "what did i open first a couple days back, like yesterday?", False),
])
def test_stress_accept_rejects_made_up_time_details(key, meaning, q, ok):
    spec = {"type": "order", "order": "first", "phrase_key": key, "meaning": meaning, "cue": r".", "stress": True}
    assert stress_accept(spec, q) is ok


def test_stress_frequency_must_say_what_about():
    spec = {"type": "frequency", "title": "Diabetic foot ulcers", "stress": True}
    assert not stress_accept(spec, "which page i kept going back to on this site?")
    assert stress_accept(spec, "what's the page i kept going back to about diabetic foot pain?")
