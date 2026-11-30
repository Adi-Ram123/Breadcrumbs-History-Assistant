"""LLM answer writer. Implements app.ports.AnswerWriter.

The executor (first stage + reranker) has already picked and ordered the entries.
The writer sees the top 10 with their visit times and titles (no URLs or page text,
proposal decision 6) and writes one or two sentences that cite only their ids.
The backend's verifier drops any answer that cites anything else and falls back
to the template answer; so does any error raised here (bad JSON, no response).
"""

import json
import re
from datetime import datetime
from typing import Literal

from app.ports import LLMClient
from app.schemas.api import Answer, Result
from app.schemas.intent import Intent

TOP_N = 10

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "cited": {"type": "array", "items": {"type": "string"}}},
    "required": ["text", "cited"],
}

SYSTEM = (
    "You answer questions about the user's own browsing history. "
    "You are given the entries a search system found, best match first, each with its id, "
    "when it happened (in the user's timezone), whether it was a search or a page visit, and its title. "
    "Answer in one or two short sentences using only these entries. Say when it happened if that helps. "
    "If none of the entries answers the question, say so. "
    "Resolve words like today and yesterday against the time the question was asked. "
    'Reply with JSON only: {"text": "<answer>", "cited": ["<id>", ...]}, citing at most 3 ids you used.'
)


def _when(t: datetime) -> str:
    return f"{t.strftime('%a %Y-%m-%d')} {t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


def format_entries(results: list[Result]) -> str:
    lines = []
    for r in results[:TOP_N]:
        what = f'searched "{r.query}"' if r.kind == "search" and r.query else f'visited "{r.title or r.url}"'
        lines.append(f"[{r.id}] {_when(r.visit_time)} {what}")
    return "\n".join(lines)


def build_messages(question: str, results: list[Result], now: datetime) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Entries:\n{format_entries(results)}\n\nAsked: {_when(now)}\nQuestion: {question}"},
    ]


def parse_answer(raw: str) -> Answer:
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
    m = re.search(r"\{.*\}", raw, flags=re.S)
    data = json.loads(m.group(0)) if m else _cut_off(raw)
    text = str(data.get("text", "")).strip()
    cited = data.get("cited", [])
    if not text or not isinstance(cited, list):
        raise ValueError("answer JSON is missing text or cited")
    return Answer(text=text, cited=[str(c) for c in cited])


def _cut_off(raw: str) -> dict:
    """A reply that hit the token limit: keep the finished text and every finished id, drop the cut one."""
    text = re.search(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)
    cited = re.search(r'"cited"\s*:\s*\[(.*)', raw, flags=re.S)
    if not text or not cited:
        raise ValueError("no JSON object in model output")
    return {"text": json.loads(f'"{text.group(1)}"'), "cited": re.findall(r'"((?:[^"\\]|\\.)*)"', cited.group(1))}


class LLMAnswerWriter:
    mode: Literal["llm", "template"] = "llm"

    def __init__(self, mode: str, client: LLMClient | None = None) -> None:
        self.llm_mode = mode  # live | replay | record, passed to the LLMClient
        self._client = client

    @property
    def client(self) -> LLMClient:
        if self._client is None:
            from breadcrumbs_ml.runtime.llm_client import LocalLLMClient

            self._client = LocalLLMClient(self.llm_mode)
        return self._client

    def write(self, question: str, intent: Intent, results: list[Result], now: datetime) -> Answer:
        raw = self.client.complete(build_messages(question, results, now), ANSWER_SCHEMA)
        return parse_answer(raw)
