from datetime import datetime

from app.ports import RerankCandidate
from breadcrumbs_ml.ltr.cv import folds, graded


def _c(i, url, ms, kind="visit", q=None):
    return RerankCandidate(id=i, kind=kind, title="t", url=url, query=q, visit_time_ms=ms, visit_count=1, from_search=False)


def test_graded_labels_page_window_and_narrow():
    rng = ["2026-09-01T00:00:00-05:00", "2026-09-02T00:00:00-05:00"]
    lo = int(datetime.fromisoformat(rng[0]).timestamp() * 1000)
    cands = [_c("a", "https://x.com/p", lo + 1000), _c("b", "https://x.com/p", lo - 10**8),
             _c("c", "https://y.com/q", lo + 2000), _c("d", "https://z.com/r", lo - 10**8)]
    q = {"cands": cands, "expected_ids": ["a"], "range": rng, "type": "topic_time"}
    assert list(graded(q)) == [2, 1, 1, 0]  # expected, same page other time, in window not expected, other
    q = {"cands": cands[:3], "expected_ids": ["a", "c"], "range": rng, "type": "time_only", "narrow_ids": ["c"]}
    assert list(graded(q)) == [2, 1, 3]


def test_folds_never_share_answer_keys():
    qs = [{"id": f"q{i}", "now": f"2026-0{7 + i % 3}-10", "keys": {f"p{i % 10}"}} for i in range(60)]
    for tr, te in folds(qs, k=6):
        held = set().union(*(qs[i]["keys"] for i in te))
        assert not any(qs[i]["keys"] & held for i in tr)


def test_generic_features_shape_and_day_position():
    from zoneinfo import ZoneInfo

    from breadcrumbs_ml.ltr.features import NAMES, featurize, host_sim

    now = datetime(2026, 9, 3, 12, tzinfo=ZoneInfo("America/Chicago"))
    base = int(datetime(2026, 9, 2, 8, tzinfo=ZoneInfo("America/Chicago")).timestamp() * 1000)
    cands = [_c("a", "https://nytimes.com/x", base), _c("b", "https://x.com/p", base + 3600_000),
             _c("c", "https://x.com/q", base + 86400_000)]
    X = featurize("the nytimes page", cands, [0.1, 0.5, 0.2], now, "America/Chicago")
    col = {n: X[:, i] for i, n in enumerate(NAMES)}
    assert X.shape == (3, len(NAMES))
    assert list(col["day_pos_first"]) == [0, 1, 0] and list(col["days_back"]) == [1, 1, 0]
    assert host_sim("the nytimes page", "https://www.nytimes.com/") > host_sim("the nytimes page", "https://x.com/")


def test_group_ce_pools_by_day():
    import numpy as np

    from breadcrumbs_ml.ltr.features import _group_ce

    keys = np.array([0, 0, 1, 1, 1])
    z = np.array([1.0, 0.0, 3.0, 2.0, -1.0])
    gmax, gtop3, grank, rin, gap = _group_ce(keys, z)
    assert list(gmax) == [1, 1, 3, 3, 3] and list(grank) == [1, 1, 0, 0, 0]
    assert list(rin) == [0, 1, 0, 1, 2] and list(gap) == [0, -1, 0, -1, -4]
    assert np.isclose(gtop3[2], 4 / 3)
