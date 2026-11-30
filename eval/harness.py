"""Score the app against hand-written questions, stage by stage, with the names in eval/pass_bars.toml.

- label: the parser's Intent against the expected Intent (kind and time range exact; topic exact).
- fetch: the executor given the expected Intent must return exactly the expected ids.
- end_to_end: /ask as the side panel calls it; recall of the expected ids (precision is reported too).
- answer: ids the answer writer cited that are not in the database, before the verifier filters them.

Questions run through the real /ask route with their own fixed `now` (DEBUG_FIXED_NOW), on a fresh database
loaded with the seed history, so every run of the same build gives the same numbers.
"""

from datetime import datetime

from fastapi.testclient import TestClient

from app.db.connection import connect
from app.executor import execute
from app.main import create_app
from app.schemas.intent import Intent
from app.seed import load_seed_items, reset_db


def _same_range(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(datetime.fromisoformat(str(a[k])) == datetime.fromisoformat(str(b[k])) for k in ("start", "end"))


def _topic(t: str | None) -> str:
    return (t or "").strip().lower()


class _CitationSpy:
    """Wraps the answer writer to keep what it cited before the verifier sees it."""

    def __init__(self, writer):
        self.writer, self.mode, self.cited = writer, writer.mode, []

    def write(self, question, intent, results, now):
        answer = self.writer.write(question, intent, results, now)
        self.cited.extend(answer.cited)
        return answer


def run_eval(questions: list[dict], seed: list[dict], settings, **components) -> dict:
    """Seed a fresh DB at `settings.db_path`, run every question, and return the per-stage scores and misses."""
    reset_db(settings.db_path)
    settings = settings.model_copy(update={"debug_fixed_now": True})
    app = create_app(settings, **components)
    misses, kind_time, topic, fetch, recall, precision = [], 0, 0, 0, [], []
    with TestClient(app) as client:
        state = app.state
        spy = _CitationSpy(state.answer_writer) if state.answer_writer.mode == "llm" else None
        if spy:
            state.answer_writer = spy
        conn = connect(settings.db_path)
        load_seed_items(conn, seed, state.embedder)
        for q in questions:
            exp_intent, expected = q["expected_intent"], set(q["expected_ids"])
            ask = client.post("/ask", json={"question": q["question"], "tz": q["tz"], "now": q["now"]}).json()
            got = ask["intent"]
            ok_kt = got["kind"] == exp_intent["kind"] and _same_range(got["time_range"], exp_intent["time_range"])
            ok_topic = _topic(got["topic"]) == _topic(exp_intent["topic"])
            fetched = {r.id for r in execute(conn, Intent(**exp_intent), state.embedder, q["tz"], reranker=state.reranker,
                                             now=datetime.fromisoformat(q["now"]), question=q["question"],
                                             **getattr(state.reranker, "pool", {}))}
            returned = [r["id"] for r in ask["results"]]
            hit = expected & set(returned)
            recall.append(len(hit) / len(expected) if expected else float(not returned))
            precision.append(len(hit) / len(returned) if returned else float(not expected))
            kind_time, topic, fetch = kind_time + ok_kt, topic + ok_topic, fetch + (fetched == expected)
            if spy and ask["mode"] == "results":
                client.post("/answer", json={"ask_id": ask["ask_id"]})
            if not (ok_kt and ok_topic and fetched == expected and expected <= set(returned)):
                misses.append({"id": q["id"], "question": q["question"], "intent": got, "fetched": sorted(fetched),
                               "returned": returned, "expected_ids": sorted(expected)})
        stored = {r[0] for r in conn.execute("select id from entries")}
        conn.close()
    n = len(questions) or 1
    return {
        "n": len(questions),
        "label": {"intent_kind_time_exact": kind_time / n, "intent_topic_exact": topic / n},
        "fetch": {"fetch_exact_set": fetch / n},
        "end_to_end": {"e2e_recall_min": sum(recall) / n, "e2e_precision": sum(precision) / n},
        "answer": {"invented_citations_max": sum(c not in stored for c in spy.cited) if spy else 0},
        "misses": misses,
    }


def check_bars(report: dict, bars: dict) -> list[str]:
    """Each bar the report misses, as 'section.name value op bar'. Bars the report doesn't measure are skipped."""
    failed = []
    for section, limits in bars.items():
        for name, bar in limits.items():
            value = report.get(section, {}).get(name)
            if value is None:
                continue
            if name.endswith("_max") and value > bar:
                failed.append(f"{section}.{name} {value:g} > {bar:g}")
            elif not name.endswith("_max") and value < bar:
                failed.append(f"{section}.{name} {value:g} < {bar:g}")
    return failed
