"""The harness scores each stage against eval/pass_bars.toml. Expected values below are worked out by hand."""

from fakes import FakeEmbedder, make_settings
from harness import check_bars, run_eval

from app.schemas.api import Answer
from app.schemas.intent import Intent

NOW = "2026-11-03T10:00:00-06:00"
TZ = "America/Chicago"
SEED = [  # two Sunday searches and one Monday visit
    {"id": "s001", "kind": "search", "url": "https://www.google.com/search?q=ramen", "query": "ramen",
     "title": "ramen - Google Search", "visit_time": "2026-11-01T12:00:00-06:00", "source": "seed"},
    {"id": "s002", "kind": "search", "url": "https://www.google.com/search?q=denver", "query": "denver",
     "title": "denver - Google Search", "visit_time": "2026-11-01T18:00:00-06:00", "source": "seed"},
    {"id": "v001", "kind": "visit", "url": "https://example.com/ramen", "title": "Ramen recipe",
     "visit_time": "2026-11-02T09:00:00-06:00", "source": "seed"},
]
SUNDAY = {"start": "2026-11-01T00:00:00-05:00", "end": "2026-11-02T00:00:00-06:00"}
QUESTIONS = [
    {"id": "q1", "question": "what did I search 2 days ago?", "now": NOW, "tz": TZ,
     "expected_intent": {"kind": "search", "time_range": SUNDAY, "topic": None, "limit": None, "order": "recent"},
     "expected_ids": ["s001", "s002"]},
    {"id": "q2", "question": "ramen pages", "now": NOW, "tz": TZ,
     "expected_intent": {"kind": "visit", "time_range": None, "topic": "ramen", "limit": None, "order": "relevance"},
     "expected_ids": ["v001"]},
]


class ScriptedParser:
    """Right on q1; on q2 it reads kind=any instead of visit (a label miss whose results still include v001)."""

    name = "scripted"

    def parse(self, question, now, tz):
        if question.startswith("what did I search"):
            return Intent(**QUESTIONS[0]["expected_intent"])
        return Intent(kind="any", topic="ramen", order="relevance")


class InventingWriter:
    mode = "llm"

    def write(self, question, intent, results, now):
        return Answer(text="You searched it.", cited=[results[0].id, "e_not_in_history"])


def test_scores_each_stage(tmp_path):
    report = run_eval(QUESTIONS, SEED, make_settings(tmp_path), parser=ScriptedParser(), embedder=FakeEmbedder(),
                      answer_writer=InventingWriter())
    assert report["n"] == 2
    assert report["label"] == {"intent_kind_time_exact": 0.5, "intent_topic_exact": 1.0}
    assert report["fetch"] == {"fetch_exact_set": 1.0}
    assert report["end_to_end"]["e2e_recall_min"] == 1.0  # q2 read as "any" still returns v001
    assert report["answer"] == {"invented_citations_max": 2}  # one made-up id per answer
    assert [m["id"] for m in report["misses"]] == ["q2"]


def test_check_bars_names_each_failed_bar():
    bars = {"label": {"intent_kind_time_exact": 0.9, "intent_topic_exact": 0.8}, "fetch": {"fetch_exact_set": 1.0},
            "end_to_end": {"e2e_recall_min": 0.85}, "answer": {"invented_citations_max": 0},
            "swap_rule": {"swap_rule_max_latency_ms": 200}}
    report = {"label": {"intent_kind_time_exact": 0.5, "intent_topic_exact": 1.0}, "fetch": {"fetch_exact_set": 1.0},
              "end_to_end": {"e2e_recall_min": 1.0}, "answer": {"invented_citations_max": 2}}
    assert check_bars(report, bars) == ["label.intent_kind_time_exact 0.5 < 0.9", "answer.invented_citations_max 2 > 0"]
