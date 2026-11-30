import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.ports import Embedder, RerankCandidate, Reranker, embed_query
from app.schemas.api import Result
from app.schemas.intent import Intent
from breadcrumbs_ml.runtime.answer_writer import LLMAnswerWriter, build_messages, parse_answer
from breadcrumbs_ml.runtime.embedder import SentenceTransformerEmbedder, load_embedder
from breadcrumbs_ml.runtime.llm_client import LocalLLMClient, request_key
from breadcrumbs_ml.runtime.reranker import (
    N_FEATURES,
    CrossEncoderReranker,
    days_ago_phrase,
    doc_text,
    feature_text,
    feature_vector,
    load_reranker,
)

TZ = "America/Chicago"
Z = ZoneInfo(TZ)
NOW = datetime(2026, 11, 26, 10, 0, tzinfo=Z)


def cand(at: datetime, **kw):
    base = dict(
        id="e_1", kind="visit", title="Pasta Carbonara", url="https://www.bonappetit.com/carbonara",
        query=None, visit_time_ms=int(at.timestamp() * 1000), visit_count=3, from_search=True,
    )
    return RerankCandidate(**{**base, **kw})


class FakeST:
    def __init__(self):
        self.prompts = []

    def encode(self, texts, prompt=None, normalize_embeddings=True, batch_size=32):
        self.prompts.append(prompt)
        return [[1.0, 0.0] for _ in texts]


def test_load_embedder_reads_retriever_json(tmp_path):
    (tmp_path / "retriever.json").write_text(json.dumps({"version": "v9", "dim": 2, "query_prompt": "Q: "}))
    e = load_embedder(str(tmp_path))
    assert isinstance(e, Embedder) and e.version == "v9" and e.dim == 2


def test_query_prompt_only_on_question_side(tmp_path):
    fake = FakeST()
    e = SentenceTransformerEmbedder(tmp_path, {"version": "v", "dim": 2, "query_prompt": "Q: "}, model=fake)
    e.embed(["page"])
    embed_query(e, ["question"])
    assert fake.prompts == [None, "Q: "]


def test_retriever_json_needs_version(tmp_path):
    (tmp_path / "retriever.json").write_text(json.dumps({"dim": 2}))
    with pytest.raises(ValueError):
        load_embedder(str(tmp_path))


def test_days_ago_uses_calendar_days_in_tz():
    late = datetime(2026, 11, 25, 23, 50, tzinfo=Z)
    assert days_ago_phrase(late, datetime(2026, 11, 26, 0, 10, tzinfo=Z)) == "yesterday"
    assert days_ago_phrase(datetime(2026, 11, 26, 9, 0, tzinfo=Z), NOW) == "today"
    assert days_ago_phrase(datetime(2026, 11, 23, 9, 0, tzinfo=Z), NOW) == "3 days ago"


def test_feature_text():
    c = cand(datetime(2026, 11, 24, 21, 14, tzinfo=Z))
    assert feature_text(c, NOW, TZ) == "visited 2 days ago, Tue Nov 24 9:14 pm | 3 visits | opened from search"
    assert doc_text(c) == "Pasta Carbonara | bonappetit.com/carbonara"
    s = cand(datetime(2026, 11, 25, 8, 0, tzinfo=Z), kind="search", query="carbonara", from_search=False, visit_count=1)
    assert feature_text(s, NOW.astimezone(timezone.utc), TZ).startswith("searched yesterday, Wed Nov 25 8:00 am | 1 visit")


def test_feature_vector_shape():
    assert len(feature_vector(cand(NOW - timedelta(hours=30)), NOW, TZ)) == N_FEATURES


class FakeCE:
    def __init__(self):
        self.pairs = []

    def predict(self, pairs, batch_size=32, show_progress_bar=False):
        self.pairs = pairs
        return [float(len(p[1])) for p in pairs]


def test_cross_encoder_reranker_text_features():
    fake = FakeCE()
    r = CrossEncoderReranker("x", {"version": "r1", "features": "text"}, model=fake)
    assert isinstance(r, Reranker)
    scores = r.score("carbonara yesterday", [cand(NOW - timedelta(days=1))], NOW, TZ)
    assert len(scores) == 1 and "visited yesterday" in fake.pairs[0][1]


def test_load_reranker_plain_path_has_no_features(tmp_path):
    r = load_reranker(str(tmp_path))
    assert r.features == "none"


def results():
    return [
        Result(id="e_a", kind="visit", title="Dune Part Two", url="https://x.com", visit_time=NOW - timedelta(days=1)),
        Result(id="e_b", kind="search", title="", url="https://g.com", query="dune showtimes", visit_time=NOW),
    ]


def test_prompt_has_ids_times_and_titles_only():
    msg = build_messages("last movie?", results(), NOW)[1]["content"]
    assert "[e_a] Wed 2026-11-25 10:00 am visited \"Dune Part Two\"" in msg
    assert 'searched "dune showtimes"' in msg and "x.com" not in msg


def test_prompt_caps_at_ten():
    many = [results()[0].model_copy(update={"id": f"e_{i}"}) for i in range(15)]
    assert build_messages("q", many, NOW)[1]["content"].count("[e_") == 10


def test_prompt_states_when_the_question_is_asked():
    # Without it the model guessed the date: "Yesterday was Friday, October 30" on Nov 30.
    msg = build_messages("what did I search yesterday?", results(), NOW)[1]["content"]
    assert "Asked: Thu 2026-11-26 10:00 am" in msg


def test_parse_answer_keeps_whole_ids_from_a_cut_off_reply():
    # A reply that hit the token limit mid-list used to fail as "no JSON object" and fall back to the template.
    a = parse_answer('{"text": "You searched for fonts on Monday.", "cited": ["e_a", "e_b", "e_')
    assert a.text == "You searched for fonts on Monday." and a.cited == ["e_a", "e_b"]


def test_parse_answer():
    a = parse_answer('<think>x</think>Sure: {"text": "You watched Dune.", "cited": ["e_a"]}')
    assert a.text == "You watched Dune." and a.cited == ["e_a"]
    with pytest.raises(ValueError):
        parse_answer("no json")


class FakeLLM:
    mode = "replay"

    def complete(self, messages, json_schema):
        return '{"text": "Dune, yesterday.", "cited": ["e_a"]}'


def test_writer_uses_client():
    w = LLMAnswerWriter("replay", client=FakeLLM())
    assert w.write("q", Intent(kind="any", order="relevance"), results(), NOW).cited == ["e_a"]


def test_llm_client_record_then_replay(tmp_path, monkeypatch):
    path = tmp_path / "r.jsonl"
    rec = LocalLLMClient("record", model_path="m", replay_path=path)
    monkeypatch.setattr(rec, "_generate", lambda messages: '{"text": "hi", "cited": []}')
    msgs = [{"role": "user", "content": "q"}]
    assert rec.complete(msgs, {}) == '{"text": "hi", "cited": []}'
    rep = LocalLLMClient("replay", model_path="m", replay_path=path)
    assert rep.complete(msgs, {}) == '{"text": "hi", "cited": []}'
    with pytest.raises(KeyError):
        rep.complete([{"role": "user", "content": "other"}], {})
    assert request_key("m", msgs, {}) != request_key("m2", msgs, {})


def test_export_describe_is_model_agnostic(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("export_retriever", "ml/scripts/export_retriever.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (tmp_path / "1_Pooling").mkdir()
    (tmp_path / "1_Pooling" / "config.json").write_text(json.dumps({"word_embedding_dimension": 1024, "pooling_mode_cls_token": True}))
    (tmp_path / "config_sentence_transformers.json").write_text(json.dumps({"prompts": {"query": "query: "}}))
    (tmp_path / "config.json").write_text(json.dumps({"_name_or_path": "Snowflake/snowflake-arctic-embed-l-v2.0"}))
    (tmp_path / "modules.json").write_text(json.dumps([{"type": "x.Normalize"}]))
    d = mod.describe(tmp_path)
    assert d["dim"] == 1024 and d["pooling"] == "cls" and d["query_prompt"] == "query: "
