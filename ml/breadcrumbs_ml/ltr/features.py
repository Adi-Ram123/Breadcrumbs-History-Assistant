"""Generic LTR features (architecture v3): the same for every question, no parser, no word lists, no regex.

One row per (question, candidate), relative to the pool and the `now` passed in:
  cross-encoder score, its rank, gap to the best and z-score; first-stage score, rank and gap;
  hours since the visit, calendar days back, weekday, hour; visit count and its rank;
  rank by time in the pool; its rank in its local day (history) and latest-on-site (history); position within its local day (from the start and from the end) and how many pool
  entries share that day; search or visit, opened from a search;
  question-to-host character 3-gram similarity; pool size;
  cross-encoder evidence pooled by local day and by 3-hour block: the group's best z, mean of its top 3, the group's
  rank among groups, and the candidate's cross-encoder rank and gap inside its group.
"""

from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import numpy as np

from app.ports import RerankCandidate

NAMES = [
    "ce", "ce_rank", "ce_gap", "ce_z",
    "fs", "fs_rank", "fs_gap",
    "log_hours", "days_back", "weekday", "hour",
    "log_visits", "visits_rank",
    "recency_rank", "day_pos_first", "day_pos_last", "day_n", "day_rank", "latest_on_site",
    "day_left", "part_rank", "part_left",
    "in_range", "range_rank", "range_left", "site_match", "kind_match",
    "is_search", "from_search",
    "host_sim", "host_sim_rank",
    "pool_n",
    "day_ce_max", "day_ce_top3", "day_ce_rank", "ce_rank_in_day", "ce_gap_day",
    "blk_ce_max", "blk_ce_rank", "ce_rank_in_blk",
]


def _group_ce(keys: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, ...]:
    """Per candidate: its group's max z, mean top-3 z, the group's rank by max z, its rank and gap inside the group."""
    n = len(z)
    gmax, gtop3, grank, rin, gap = (np.zeros(n) for _ in range(5))
    groups = np.unique(keys)
    best = {}
    for k in groups:
        idx = np.flatnonzero(keys == k)
        zz = np.sort(z[idx])[::-1]
        best[k] = zz[0]
        gmax[idx], gtop3[idx] = zz[0], zz[:3].mean()
        rin[idx] = _rank(z[idx])
        gap[idx] = z[idx] - zz[0]
    order = sorted(groups, key=lambda k: -best[k])
    pos = {k: i for i, k in enumerate(order)}
    for k in groups:
        grank[keys == k] = pos[k]
    return gmax, gtop3, grank, rin, gap


def _rank(values: np.ndarray, desc: bool = True) -> np.ndarray:
    order = np.argsort(-values if desc else values, kind="stable")
    r = np.empty(len(values))
    r[order] = np.arange(len(values))
    return r


def _grams(s: str, n: int = 3) -> set[str]:
    s = "".join(ch for ch in s.lower() if ch.isalnum())
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def host_sim(question: str, url: str) -> float:
    """Share of the host's character 3-grams that occur in the question (0..1), TLD dropped: the executor's
    host_similarity, so the host-expansion pool and this feature agree."""
    from app.executor import host_similarity

    return host_similarity(question, (urlsplit(url).hostname or "").removeprefix("www."))


def _log_fact(cands: list[RerankCandidate], name: str) -> np.ndarray:
    """log1p of an order fact the backend fills; NaN when it is unknown (LightGBM handles missing values)."""
    return np.array([np.log1p(v) if (v := getattr(c, name, None)) is not None else np.nan for c in cands])


def _bool_fact(cands: list[RerankCandidate], name: str) -> np.ndarray:
    return np.array([np.nan if (v := getattr(c, name, None)) is None else float(v) for c in cands])


def featurize(question: str, cands: list[RerankCandidate], ce: list[float], now: datetime, tz: str, res=None) -> np.ndarray:
    n = len(cands)
    if n == 0:
        return np.zeros((0, len(NAMES)))
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    ce_a = np.asarray(ce, dtype=float)
    fs = np.array([c.first_stage_score if c.first_stage_score is not None else np.nan for c in cands])
    fs_filled = np.nan_to_num(fs, nan=-1.0)
    t = np.array([c.visit_time_ms for c in cands], dtype=float)
    vc = np.array([c.visit_count for c in cands], dtype=float)
    local = [datetime.fromtimestamp(x / 1000, zone) for x in t]
    days = np.array([(today - d.date()).days for d in local], dtype=float)
    pos_first, pos_last, day_n = np.zeros(n), np.zeros(n), np.zeros(n)
    for d in np.unique(days):
        idx = np.flatnonzero(days == d)
        pos_first[idx] = _rank(t[idx], desc=False)
        pos_last[idx] = _rank(t[idx], desc=True)
        day_n[idx] = len(idx)
    hs = np.array([host_sim(question, c.url) for c in cands])
    cols = {
        "ce": ce_a, "ce_rank": _rank(ce_a), "ce_gap": ce_a - ce_a.max(), "ce_z": (ce_a - ce_a.mean()) / (ce_a.std() + 1e-6),
        "fs": fs, "fs_rank": _rank(fs_filled), "fs_gap": fs - np.nanmax(fs_filled),
        "log_hours": np.log1p(np.maximum(0.0, now.timestamp() * 1000 - t) / 3.6e6), "days_back": days,
        "weekday": np.array([d.weekday() for d in local], dtype=float),
        "hour": np.array([d.hour + d.minute / 60 for d in local]),
        "log_visits": np.log1p(vc), "visits_rank": _rank(vc + t / 1e15),
        "recency_rank": _rank(t), "day_pos_first": pos_first, "day_pos_last": pos_last, "day_n": day_n,
        "day_rank": np.array([np.log1p(c.day_rank) if getattr(c, "day_rank", None) else np.nan for c in cands]),
        "day_left": _log_fact(cands, "day_left"), "part_rank": _log_fact(cands, "part_rank"),
        "part_left": _log_fact(cands, "part_left"),
        "in_range": _bool_fact(cands, "in_range"), "range_rank": _log_fact(cands, "range_rank"),
        "range_left": _log_fact(cands, "range_left"), "site_match": _bool_fact(cands, "site_match"),
        "kind_match": _bool_fact(cands, "kind_match"),
        "latest_on_site": np.array([np.nan if getattr(c, "latest_on_site", None) is None else float(c.latest_on_site)
                                    for c in cands]),
        "is_search": np.array([float(c.kind == "search") for c in cands]),
        "from_search": np.array([float(c.from_search) for c in cands]),
        "host_sim": hs, "host_sim_rank": _rank(hs + 1e-9 * ce_a),
        "pool_n": np.full(n, float(n)),
    }
    z = cols["ce_z"]
    cols["day_ce_max"], cols["day_ce_top3"], cols["day_ce_rank"], cols["ce_rank_in_day"], cols["ce_gap_day"] = \
        _group_ce(days, z)
    blk = days * 8 + np.array([d.hour // 3 for d in local], dtype=float)
    cols["blk_ce_max"], _, cols["blk_ce_rank"], cols["ce_rank_in_blk"], _ = _group_ce(blk, z)
    return np.column_stack([cols[k] for k in NAMES])
