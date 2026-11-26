"""Reranker loader. Implements app.ports.Reranker.

RERANKER in backend/.env is either a plain CrossEncoder (a local path or a cached
Hugging Face id, scored on `title | url` only) or an export in
ml/models/reranker/<version>/ with a reranker.json:

    {"version": "...", "base_model": "...", "features": "none" | "text" | "data", "max_length": 256}

- features "none": the pair is (question, "title | url").
- features "text" (Option 1): the history features are written into the page text,
  e.g. "Pasta Carbonara | bonappetit.com/carbonara | visited yesterday, Tue Nov 24 9:14 pm | 3 visits | opened from search".
- features "data" (Option 2): the cross-encoder's pooled vector and a feature vector
  go into one small layer (see breadcrumbs_ml.runtime.feature_reranker).

Features are relative to the `now` passed in; nothing here reads the clock.
"""

import json
import math
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote_plus
from typing import Any
from zoneinfo import ZoneInfo

from app.index.chunking import display_url
from app.ports import RerankCandidate, Reranker

REPO_ROOT = Path(__file__).resolve().parents[3]


MAX_URL = 100  # characters of the URL the reranker reads; the training URLs (synthetic history) are shorter


def compact_url(url: str) -> str:
    """display_url, unchanged when it is short. A long one (real Google searches carry hundreds of characters of
    tracking parameters) keeps the host and path, plus q= for searches, cut to MAX_URL, so the fact text after
    it (searched / visited, the date, the order tokens) still fits in the cross-encoder's window."""
    s = display_url(url)
    if len(s) <= MAX_URL:
        return s
    head, _, query = s.partition("?")
    q = parse_qs(query).get("q")
    if q:
        head += "?q=" + quote_plus(q[0])
    return head[:MAX_URL]


def doc_text(c: RerankCandidate) -> str:
    """The page as the research rerankers saw it: `title | url-without-scheme` (long URLs compacted)."""
    title = c.title or c.query or ""
    if c.kind == "search" and c.query:
        title = c.query
    return f"{title} | {compact_url(c.url)}"


def _clock(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'am' if dt.hour < 12 else 'pm'}"


def days_ago_phrase(visit: datetime, now: datetime) -> str:
    """Calendar days in the user's timezone, so "yesterday" means the previous date, not 24 hours."""
    days = (now.date() - visit.date()).days
    if days <= 0:
        mins = max(0, int((now.timestamp() - visit.timestamp()) // 60))
        if mins < 60:
            return "just now" if mins < 2 else f"{mins} minutes ago"
        return "today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{days // 30} months ago"


def feature_text(c: RerankCandidate, now: datetime, tz: str) -> str:
    """Option 1: history features as text."""
    zone = ZoneInfo(tz)
    visit = datetime.fromtimestamp(c.visit_time_ms / 1000, zone)
    local_now = now.astimezone(zone)
    verb = "searched" if c.kind == "search" else "visited"
    when = f"{verb} {days_ago_phrase(visit, local_now)}, {visit.strftime('%a %b')} {visit.day} {_clock(visit)}"
    parts = [when, f"{c.visit_count} visit{'s' if c.visit_count != 1 else ''}"]
    if c.from_search:
        parts.append("opened from search")
    return " | ".join(parts)


WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]
WEEK_WORDS = {0: "this week", 1: "last week", 2: "two weeks ago", 3: "three weeks ago"}


def part_of_day(hour: int) -> str:
    """Buckets as in docs/time-rules.md (morning 5-12, afternoon 12-18, evening 18-24); 0-5 is night."""
    if hour < 5:
        return "night"
    return "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"


def visits_bucket(n: int) -> str:
    return "once" if n <= 1 else "a few times" if n < 4 else "frequent"


def feature_text_v2(c: RerankCandidate, now: datetime, tz: str) -> str:
    """Option 1, v2 format: one fixed layout, every number followed by coarse bucket tokens, e.g.
    "searched | 1 days ago [yesterday] [this week] | Tuesday October 13 9:14 pm [evening] | 3 visits [a few times]".
    Calendar days and weeks (Monday start) are in the user's timezone, as in docs/time-rules.md."""
    zone = ZoneInfo(tz)
    visit = datetime.fromtimestamp(c.visit_time_ms / 1000, zone)
    local_now = now.astimezone(zone)
    days = max(0, (local_now.date() - visit.date()).days)
    weeks = (local_now.date().toordinal() - local_now.weekday() - (visit.date().toordinal() - visit.weekday())) // 7
    months = (local_now.year - visit.year) * 12 + local_now.month - visit.month
    rel = [f"{days} days ago"]
    if days <= 1:
        rel.append("[today]" if days == 0 else "[yesterday]")
    rel.append(f"[{WEEK_WORDS[weeks]}]" if weeks in WEEK_WORDS else "[last month]" if months == 1 else
               f"[{months} months ago]" if months > 1 else "[this month]")
    when = (f"{WEEKDAY_NAMES[visit.weekday()]} {MONTH_NAMES[visit.month - 1]} {visit.day} {_clock(visit)} "
            f"[{part_of_day(visit.hour)}]")
    parts = ["searched" if c.kind == "search" else "visited", " ".join(rel), when,
             f"{c.visit_count} visits [{visits_bucket(c.visit_count)}]"]
    if c.from_search:
        parts.append("opened from search")
    return " | ".join(parts)


def order_text(c: RerankCandidate) -> str:
    """The order facts the backend fills (RerankCandidate.day_rank, .latest_on_site), as text; "" when unknown."""
    parts = []
    if c.day_rank is not None:
        parts.append(f"entry {c.day_rank} of the day" + (" [first of the day]" if c.day_rank == 1 else ""))
    if c.latest_on_site is not None:
        parts.append("[latest on site]" if c.latest_on_site else "[not latest on site]")
    return " | ".join(parts)


def feature_text_v3(c: RerankCandidate, now: datetime, tz: str) -> str:
    """v2 plus the order facts, e.g. "... | 3 visits [a few times] | entry 1 of the day [first of the day] | [latest on site]"."""
    extra = order_text(c)
    return f"{feature_text_v2(c, now, tz)} | {extra}" if extra else feature_text_v2(c, now, tz)


def order_text_v4(c: RerankCandidate, tz: str) -> str:
    """v3's order facts plus the end of the day and the start / end of the entry's part of the day, e.g.
    "entry 4 of the day [last of the day] | [first of the evening] | [latest on site]". Boundary tokens only,
    the same words for every question; "" when the backend gave no order facts."""
    parts = []
    if c.day_rank is not None:
        tags = (" [first of the day]" if c.day_rank == 1 else "") + (" [last of the day]" if c.day_left == 0 else "")
        parts.append(f"entry {c.day_rank} of the day{tags}")
    if c.part_rank is not None and c.part_left is not None:
        pod = part_of_day(datetime.fromtimestamp(c.visit_time_ms / 1000, ZoneInfo(tz)).hour)
        ends = (["first"] if c.part_rank == 1 else []) + (["last"] if c.part_left == 0 else [])
        if ends:
            parts.append(" ".join(f"[{e} of the {pod}]" for e in ends))
    if c.latest_on_site is not None:
        parts.append("[latest on site]" if c.latest_on_site else "[not latest on site]")
    return " | ".join(parts)


def feature_text_v4(c: RerankCandidate, now: datetime, tz: str) -> str:
    """v2 plus order_text_v4."""
    extra = order_text_v4(c, tz)
    return f"{feature_text_v2(c, now, tz)} | {extra}" if extra else feature_text_v2(c, now, tz)


def asked_text(c: RerankCandidate) -> str:
    """What the parser read, as boundary tokens: "[in the asked time] [last in the asked time]", "[on the asked site]".
    "" when the parser read no time or site."""
    t = []
    if c.in_range is not None:
        if c.in_range:
            t.append("[in the asked time]")
            if c.range_rank == 1:
                t.append("[first in the asked time]")
            if c.range_left == 0:
                t.append("[last in the asked time]")
        else:
            t.append("[outside the asked time]")
    if c.site_match is not None:
        t.append("[on the asked site]" if c.site_match else "[not the asked site]")
    return " ".join(t)


def feature_text_v5(c: RerankCandidate, now: datetime, tz: str) -> str:
    """v4 plus asked_text."""
    extra = asked_text(c)
    v4 = feature_text_v4(c, now, tz)
    return f"{v4} | {extra}" if extra else v4


FEATURE_TEXT = {"v1": feature_text, "v2": feature_text_v2, "v3": feature_text_v3, "v4": feature_text_v4,
                "v5": feature_text_v5}


N_FEATURES = 12


def feature_vector(c: RerankCandidate, now: datetime, tz: str) -> list[float]:
    """Option 2: the same features as numbers (scaled to roughly [-1, 1])."""
    zone = ZoneInfo(tz)
    visit = datetime.fromtimestamp(c.visit_time_ms / 1000, zone)
    local_now = now.astimezone(zone)
    hours = max(0.0, (now.timestamp() - visit.timestamp()) / 3600)
    days = (local_now.date() - visit.date()).days
    return [
        math.log1p(hours) / 10,
        min(days, 400) / 400,
        float(days == 0),
        float(days == 1),
        float(2 <= days < 7),
        math.sin(2 * math.pi * visit.weekday() / 7),
        math.cos(2 * math.pi * visit.weekday() / 7),
        math.sin(2 * math.pi * visit.hour / 24),
        math.cos(2 * math.pi * visit.hour / 24),
        math.log1p(c.visit_count) / 5,
        float(c.from_search),
        float(c.kind == "search"),
    ]


class CrossEncoderReranker:
    """Any sentence-transformers CrossEncoder. The model loads on first use."""

    def __init__(self, path: str, cfg: dict[str, Any] | None = None, model: Any = None) -> None:
        cfg = cfg or {}
        self.path = path
        self.name = cfg.get("version", Path(path).name)
        self.features = cfg.get("features", "none")
        self.pool = cfg.get("pool", {})  # executor candidate-pool settings (rerank_k, rerank_cover_*, ...)
        import os

        # inference settings: reranker.json, or BREADCRUMBS_CE_* for experiments (speed-ups are kept only when the
        # varied-wording CV R@1 drops by at most 1 point)
        self.max_length = int(os.environ.get("BREADCRUMBS_CE_MAXLEN") or cfg.get("infer_max_length") or cfg.get("max_length", 256))
        self.batch_size = int(os.environ.get("BREADCRUMBS_CE_BATCH") or cfg.get("batch_size", 32))  # 0 = all candidates in one pass
        self.dtype = os.environ.get("BREADCRUMBS_CE_DTYPE") or cfg.get("dtype", "float32")
        self.feature_text = FEATURE_TEXT[cfg.get("text_format", "v1")]
        if self.features not in ("none", "text"):
            raise ValueError(f"CrossEncoderReranker cannot use features={self.features!r}")
        self._model = model

    def _get(self):
        if self._model is None:
            from sentence_transformers import CrossEncoder

            import os

            device = os.environ.get("BREADCRUMBS_DEVICE") or None
            self._model = CrossEncoder(self.path, max_length=self.max_length, local_files_only=True, device=device)
            if self.dtype != "float32":
                import torch

                self._model.model.to(getattr(torch, self.dtype))
        return self._model

    def page_text(self, c: RerankCandidate, now: datetime, tz: str) -> str:
        text = doc_text(c)
        if self.features == "text":
            text = f"{text} | {self.feature_text(c, now, tz)}"
        return text

    def score(self, question: str, candidates: list[RerankCandidate], now: datetime, tz: str) -> list[float]:
        if not candidates:
            return []
        pairs = [(question, self.page_text(c, now, tz)) for c in candidates]
        scores = self._get().predict(pairs, batch_size=self.batch_size or len(pairs), show_progress_bar=False)
        return [float(s) for s in scores]


def _resolve(path: str) -> Path:
    p = Path(path)
    if not p.is_absolute() and not p.exists() and (REPO_ROOT / path).exists():
        p = REPO_ROOT / path
    return p


def load_reranker(path: str) -> Reranker:
    p = _resolve(path)
    cfg_file = p / "reranker.json"
    if not cfg_file.exists():
        return CrossEncoderReranker(str(p) if p.exists() else path)
    cfg = json.loads(cfg_file.read_text())
    if cfg.get("features") == "ltr":
        from breadcrumbs_ml.runtime.ltr_reranker import LTRReranker

        return LTRReranker.load(p, cfg)
    if cfg.get("features") == "data":
        from breadcrumbs_ml.runtime.feature_reranker import FeatureReranker

        return FeatureReranker.load(p, cfg)
    return CrossEncoderReranker(str(p), cfg)
