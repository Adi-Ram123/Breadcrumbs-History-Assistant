from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from app.ports import RerankCandidate, Reranker
from breadcrumbs_ml.ltr.features import NAMES, featurize
from breadcrumbs_ml.runtime.ltr_reranker import LTRReranker

TZ = "America/Chicago"
Z = ZoneInfo(TZ)
NOW = datetime(2026, 11, 3, 10, 0, tzinfo=Z)


def cand(i, days_ago, url="https://a.com/x", count=1, kind="visit"):
    t = NOW - timedelta(days=days_ago, hours=i)
    return RerankCandidate(id=f"e{i}", kind=kind, title=f"page {i}", url=url, query=None,
                           visit_time_ms=int(t.timestamp() * 1000), visit_count=count, from_search=False,
                           first_stage_score=0.5 - i / 100)


def col(X, name):
    return X[:, NAMES.index(name)]


def test_generic_features_need_no_parser():
    q = "What was the first page I opened yesterday on nytimes.com?"
    cs = [cand(0, 1, "https://www.nytimes.com/a"), cand(1, 1, "https://www.nytimes.com/b"), cand(2, 1), cand(3, 5)]
    X = featurize(q, cs, [3.0, 2.0, 1.0, 0.0], NOW, TZ)
    assert X.shape == (4, len(NAMES))
    assert list(col(X, "ce_rank")) == [0, 1, 2, 3]
    # host similarity: nytimes in the question, a.com is not
    assert col(X, "host_sim")[0] == 1.0 and col(X, "host_sim")[2] == 0.0
    # position within its day inside the pool: e2, e1, e0 are 08:00, 09:00, 10:00 on the same day
    assert list(col(X, "day_pos_first")) == [2, 1, 0, 0] and list(col(X, "day_pos_last")) == [0, 1, 2, 0]
    assert list(col(X, "recency_rank")) == [0, 1, 2, 3]


def test_features_do_not_read_the_question_beyond_host_similarity():
    cs = [cand(0, 1), cand(1, 4)]
    a = featurize("what did I open yesterday?", cs, [1.0, 0.0], NOW, TZ)
    b = featurize("the latest thing I googled", cs, [1.0, 0.0], NOW, TZ)
    assert np.array_equal(np.nan_to_num(a, nan=-9), np.nan_to_num(b, nan=-9))


class FakeCE:
    name = "fake-ce"

    def __init__(self):
        self.calls = 0

    def score(self, question, candidates, now, tz):
        self.calls += 1
        return [float(len(c.title)) for c in candidates]


class FakeBooster:
    def predict(self, X, raw_score=False):
        return X[:, 0] + X[:, 1]


def test_one_cross_encoder_pass_and_one_final_score():
    ce = FakeCE()
    rr = LTRReranker("ltr-test", ce, FakeBooster(), ["ce_rank", "ce"], floor=None)
    assert isinstance(rr, Reranker)
    cs = [cand(0, 1), cand(1, 4)]
    out = rr.score("what did I open yesterday?", cs, NOW, TZ)
    assert ce.calls == 1 and len(out) == 2 and out[0] != out[1]
    assert rr.score("x", [], NOW, TZ) == [] and ce.calls == 1


def test_min_ce_marks_candidates_the_cross_encoder_finds_unrelated():
    # FakeCE scores by title length: "page 1" and "page 10" -> 6.0 and 7.0
    rr = LTRReranker("ltr-test", FakeCE(), FakeBooster(), ["ce_rank", "ce"], floor=None, min_ce=6.5)
    cs = [cand(1, 1), cand(10, 1)]
    out = rr.score("q", cs, NOW, TZ)
    assert out[0] is None and isinstance(out[1], float)
    rr.min_ce = 100.0
    assert rr.score("q", cs, NOW, TZ) == [None, None]
    rr.min_ce = None
    assert None not in rr.score("q", cs, NOW, TZ)


def test_min_ce_comes_from_reranker_json(tmp_path, monkeypatch):
    import json

    import lightgbm  # noqa: F401  (the loader imports it)

    import breadcrumbs_ml.runtime.reranker as rmod

    (tmp_path / "ltr.json").write_text(json.dumps({"features": ["ce"], "floor": None}))
    monkeypatch.setattr(rmod, "load_reranker", lambda p: FakeCE())
    monkeypatch.setattr("lightgbm.Booster", lambda model_file: FakeBooster())
    rr = LTRReranker.load(tmp_path, {"version": "v", "cross_encoder": "ce", "min_ce": 1e-6})
    assert rr.min_ce == 1e-6
    assert LTRReranker.load(tmp_path, {"version": "v", "cross_encoder": "ce"}).min_ce is None


def test_a_site_named_in_the_question_counts_as_relevant():
    # The cross-encoder can miss "the last reddit page" (titles rarely say reddit); naming the site keeps it.
    rr = LTRReranker("ltr-test", FakeCE(), FakeBooster(), ["ce_rank", "ce"], floor=None, min_ce=100.0, min_host_sim=0.8)
    cs = [cand(1, 1, "https://www.reddit.com/r/x/comments/1"), cand(2, 1, "https://claude.ai/new")]
    out = rr.score("what was the last reddit page I visited", cs, NOW, TZ)
    assert isinstance(out[0], float) and out[1] is None
