"""Interfaces between the backend (Daniel) and model code in ml/ (Aditya).

The backend only talks to models through these Protocols. Implementations are
picked by name in app/registry.py from backend/.env.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from app.schemas.api import Answer, Result
from app.schemas.intent import Intent


@runtime_checkable
class Parser(Protocol):
    name: str

    def parse(self, question: str, now: datetime, tz: str) -> Intent:
        """Turn a question into an Intent. `now` and `tz` are passed in; never read the clock."""
        ...


@runtime_checkable
class Embedder(Protocol):
    name: str
    version: str  # changing it makes the backend re-embed every chunk
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one L2-normalized vector of length `dim` per text."""
        ...


@runtime_checkable
class LLMClient(Protocol):
    mode: str  # live | replay | record

    def complete(self, messages: list[dict[str, str]], json_schema: dict) -> str:
        """Return the model's JSON text, constrained to `json_schema`."""
        ...


@runtime_checkable
class AnswerWriter(Protocol):
    mode: Literal["llm", "template"]

    def write(self, question: str, intent: Intent, results: list[Result], now: datetime) -> Answer:
        """Write a short answer that cites only ids from `results`. The verifier checks this.

        `now` is when the question was asked (from /ask), so "yesterday" means the right day."""
        ...


def embed_query(embedder: Embedder, texts: list[str]) -> list[list[float]]:
    """Embed questions. Retrievers trained with a query prompt (e.g. mxbai) expose
    `embed_query`; plain embedders use `embed` for both sides."""
    fn = getattr(embedder, "embed_query", None)
    return fn(texts) if callable(fn) else embedder.embed(texts)


@dataclass(frozen=True)
class RerankCandidate:
    """One history entry the first stage kept, with the raw history facts a reranker may use.

    The backend fills these from SQLite; the reranker turns them into features
    (relative to the `now` it is given) as text or as numbers.
    """

    id: str
    kind: Literal["search", "visit"]
    title: str
    url: str
    query: str | None
    visit_time_ms: int  # UTC epoch ms
    visit_count: int  # entries for the same page or query, up to now
    from_search: bool  # a search entry came shortly before this visit
    first_stage_score: float | None = None
    day_rank: int | None = None  # 1 = the first entry of its local calendar day (entries up to now)
    latest_on_site: bool | None = None  # visits only: no later visit to the same site up to now
    day_left: int | None = None  # entries after it on its local calendar day (up to now); 0 = the last of the day
    part_rank: int | None = None  # 1 = the first entry of its part of the day (night 0-5, morning, afternoon, evening)
    part_left: int | None = None  # entries after it in its part of the day (up to now); 0 = the last of that part
    # what the parser read in the question (None: it read nothing of that kind); the reranker weighs these,
    # nothing is filtered out by them
    in_range: bool | None = None  # inside the parsed time range
    range_rank: int | None = None  # 1 + the entries earlier inside the parsed range (in-range entries only)
    range_left: int | None = None  # entries after it inside the parsed range, up to now; 0 = the last of it
    site_match: bool | None = None  # its host contains the parsed site
    kind_match: bool | None = None  # its kind is the parsed kind (search / visit)


PARTS = ((0, "night"), (5, "morning"), (12, "afternoon"), (18, "evening"))  # local start hours, as docs/time-rules.md


def part_bounds(hour: int) -> tuple[int, int]:
    """[start, end) local hours of the part of the day containing `hour`."""
    starts = [h for h, _ in PARTS] + [24]
    i = max(j for j, h in enumerate(starts[:-1]) if h <= hour)
    return starts[i], starts[i + 1]


@runtime_checkable
class Reranker(Protocol):
    name: str

    def score(self, question: str, candidates: list[RerankCandidate], now: datetime, tz: str) -> list[float | None]:
        """One score per candidate, higher is better; None marks a candidate the reranker judges unrelated to
        the question, which is dropped (none left = no match). `now` and `tz` are passed in; never read the clock."""
        ...
