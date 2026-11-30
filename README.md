# Breadcrumbs

**Breadcrumbs: History Assistant** answers questions about your own browsing history, such as "what did I search yesterday?", "what was the first page I opened today?" or "did I watch any anime last week?", and links every answer to the history entries it came from.

It is a Chrome extension with a side-panel chat (it also runs in Brave and other Chromium browsers), backed by a FastAPI service on your own machine. Storage (SQLite with sqlite-vec), the retriever, the reranker and the reply LLM (a local Qwen model) all run locally. There is no hosted API, and your history never leaves your laptop.

## How it works

**Ingest**

1. On install, on browser startup and whenever the side panel opens, the extension syncs `chrome.history` since the last sync (the first sync covers 90 days). Visits are sent oldest first in batches of 500 with title and URL, and the sync point moves after every accepted batch, so an interrupted sync resumes where it stopped. Reloads are not counted.
2. A content script also extracts each page's main text with Mozilla Readability. The visit time comes from Chrome's history, so the text attaches to the same entry instead of creating a duplicate. Google searches are stored as `kind: "search"` with the `q=` query text.
3. The backend validates each entry, stores one row per visit or search in SQLite (UTC timestamps), splits page text into chunks, and embeds them into a sqlite-vec index.

**Ask**

1. The side panel sends the question to `POST /ask`. Only this route reads the clock; `now` and the timezone are passed to everything else.
2. The **rules parser** turns it into an **Intent**: kind (search, visit or any), time range, site, topic, limit and order (recent, oldest, frequent or relevance).
3. The **executor**:
   - A time range with no history at all is a no-match, never a guess from other days.
   - **No topic left** (a short command such as "last reddit page" or "what did I search monday"): exact SQL filters on kind, time and site, sorted by the order. No model runs.
   - **A topic left:** the fine-tuned retriever builds a candidate pool, and the reranker (cross-encoder plus a LightGBM head) orders it, with the parsed kind, time and site as soft hints.
   - Repeat visits within 10 minutes collapse into one row.
4. `/ask` returns the rows and a template answer at once. The panel then calls `POST /answer`, where the **answer writer** (local Qwen) writes one or two sentences citing entries by id.
5. The **verifier** drops any answer that cites an entry the executor didn't return, and the API falls back to the template answer with the reason.

```mermaid
flowchart LR
    subgraph Chrome
        CS[Content script<br/>Readability text] --> BG[Background worker<br/>history sync]
        SP[Side panel<br/>chat UI]
    end
    BG -->|POST /ingest| API
    SP -->|POST /ask, POST /answer| API
    subgraph Local backend [FastAPI on localhost:8000]
        API[Routes] --> P[Rules parser]
        P -->|Intent| X[Executor<br/>SQL filters, retriever pool, reranker]
        X --> W[Answer writer<br/>local Qwen]
        W --> V[Verifier<br/>cites only returned IDs]
        X <--> DB[(SQLite + sqlite-vec)]
    end
```

## Repo layout

```text
extension/      Daniel   WXT + React + TypeScript: background sync, content script, side panel
backend/        Daniel   FastAPI, Pydantic, SQLite + sqlite-vec, ingest, executor, delete, verifier
ml/             Aditya   rules parser, retriever, reranker, LLM client, answer writer, training and model eval
fixtures/       shared   hand-written seed history and dev / held-back question sets
eval/           shared   evaluation harness, pass bars and recorded LLM answers
tests/mutants/  shared   deliberately wrong builds the test suite must catch
scripts/        shared   demo-check, download-models, fixture hash check, debugging evidence
docs/           shared   time-phrase rules, decisions, debugging stories, design specs and plans
```

Each owner's area has its own `CLAUDE.md` for coding agents. The root `CLAUDE.md` lists the invariants every change must keep.

## Tech stack

| Layer | Choice |
| --- | --- |
| Extension | WXT 0.21 (Manifest V3), React 19, TypeScript 6, Tailwind CSS 4, Mozilla Readability |
| Backend | Python 3.12, FastAPI, Pydantic v2, Uvicorn |
| Storage | SQLite (Python `sqlite3`) with sqlite-vec for vectors |
| Retriever | Fine-tuned Snowflake arctic-embed-l-v2.0 (dim 1024); stock all-MiniLM-L6-v2 without the v5 weights |
| Reranker | Fine-tuned gte-reranker-modernbert-base cross-encoder plus a LightGBM lambdarank head (`ltr-v5`) |
| Reply LLM | Qwen3-4B-Instruct-2507 4-bit through MLX-LM, in process (Apple Silicon); live, record and replay modes |
| API client | TypeScript types generated from the backend's OpenAPI schema (openapi-typescript) |
| Package managers | uv (Python workspace: `backend`, `ml`), Bun (extension) |
| Tests | pytest, Vitest; GitHub Actions on macOS runners |

## Getting started

Requirements: macOS on Apple Silicon (for the MLX answer writer; elsewhere use `LLM_MODE=off`), [uv](https://docs.astral.sh/uv/), [Bun](https://bun.sh), and Chrome 116 or later (side panel API) or another Chromium browser.

```bash
uv sync --all-packages
cp backend/.env.example backend/.env
cd extension && bun install && bun run build && cd ..
```

Load the extension: open `chrome://extensions`, turn on Developer mode, click **Load unpacked**, and pick `extension/dist/chrome-mv3`. Click the toolbar icon to open the side panel. The manifest has a fixed `key`, so the extension id matches `EXTENSION_ORIGIN` in `backend/.env.example`.

### Check: one command, no model weights needed

```bash
./scripts/demo-check
```

It loads the hand-written seed history (`fixtures/seed_history.json`) into a separate database (`data/demo.db`), runs the held-back questions through the real `/ask` and `/answer` routes with their fixed `now`, and scores each stage against `eval/pass_bars.toml`. It uses the rules parser and stock MiniLM (downloaded once by sentence-transformers), and answers come from recorded Qwen responses (`eval/llm_replay.jsonl`), so it runs without the 4.8 GB of v5 weights. `./scripts/demo-check --v5` runs the same check on the final models. Each currently ends with `FAIL` on one bar; see "Results: held-back questions" below for the scores and why.

### Demo: the final (v5) models

```bash
./scripts/download-models   # about 4.8 GB into ml/models/, from huggingface.co/NooYume/breadcrumbs
```

Then set in `backend/.env` and start the backend:

```bash
PARSER=rules
EMBEDDER=ml/models/retriever/snowflake-ft-first-stage-snowflake
RERANKER=ml/models/reranker/ltr-v5
LLM_MODE=live
```

```bash
DB_PATH=$PWD/data/demo.db uv run uvicorn app.main:app --app-dir backend   # the seeded demo history
uv run uvicorn app.main:app --app-dir backend                             # your own history (data/breadcrumbs.db)
```

Changing `EMBEDDER` re-embeds every stored entry at startup; on 48,000 real visits that took 18 minutes.

### Other commands

```bash
uv run pytest                                      # Python tests (backend, ml, eval, scripts)
cd extension && bun run test && bun run typecheck  # extension tests
PARSER=rules uv run python eval/run.py --set dev   # score the dev questions (without PARSER it uses the stub parser)
./scripts/demo-check --record                      # re-record the Qwen answers after a prompt or fixture change
./scripts/check-mutants                            # plant each wrong build in tests/mutants/ and check a test fails
uv run python backend/scripts/export_openapi.py && (cd extension && bun run gen:api)   # after API changes
```

## API

| Method and path | Purpose |
| --- | --- |
| `GET /health` | `{status, embedder_version, parser, llm_mode, entry_count, history_start}` |
| `POST /ingest` | `{entries: [{kind, url, query?, title, visit_time, text?, source}]}` → `{ids}` |
| `POST /ask` | `{question, tz, now?}` → `{ask_id, question, intent, results, template_answer, mode, window_counts, history_start, timings_ms}`; `mode` is `results` or `no-match` |
| `POST /answer` | `{ask_id}` → `{answer, mode, fallback_reason, timings_ms}`; `fallback_reason` is `llm_off`, `llm_error` or `rejected_citation` |
| `DELETE /entries/{id}` | Removes the entry, and its chunks and vectors when no other entry uses the page |

The full schema is in `backend/openapi.json`. `now` in `/ask` is honoured only with `DEBUG_FIXED_NOW=1` (tests and the eval harness).

## Evaluation

The core claim: starting from a seeded history and a fixed "now", the parser labels held-back questions with the correct Intent at or above the pass bars, the executor returns exactly the expected entries for every correct Intent, and no answer cites an entry that isn't in the database.

- **Harness:** `eval/run.py` (logic in `eval/harness.py`, tested in `eval/tests/`) scores four stages: label (kind and time exact, topic exact), fetch (exact id set given the expected Intent), end to end (recall and precision of `/ask`), and answer (ids the writer cited that are not in the database, counted before the verifier).
- **Expected answers** are written by hand in `fixtures/` (see `fixtures/README.md`), following `docs/time-rules.md`. Coding agents may not edit them, and the held-back questions are never shown to them.
- **Wrong builds** the suite must catch are kept as patches in `tests/mutants/` (listed in its README). `./scripts/check-mutants` plants each one, runs `uv run pytest`, expects a failure, and reverts the patch.

### Results (final model: v5)

From `docs/decisions/05-final-model.md`:

- **Owner's history** (140 short questions built locally, aggregates only): R@1 0.79, R@10 0.84 (rules + `ltr-v4`: 0.77 / 0.86). Exact on day, weekday, today and last-search questions (1.00); weaker on "last video I watched" (0.38), first / last page of a weekday (0.62) and category words ("movie", "show").
- **Synthetic CV** (September varied-wording fold, grouped and purged): R@1 0.83, R@10 0.94.

### Results: held-back questions against the pass bars

`./scripts/demo-check` and `./scripts/demo-check --v5` (12 held-back questions, recorded Qwen replies). Each configuration misses one bar, so both commands end with `FAIL` and exit code 1. That is the measured result, not a broken check; the bars are kept as proposed.

| Stage | Bar | Default (MiniLM, exact filters) | v5 |
| --- | --- | --- | --- |
| Label: kind and time exact | 0.90 | 1.00 | 1.00 |
| Label: topic exact | 0.80 | 0.83 | 0.83 |
| Fetch: exact id set | 1.00 | 1.00 | **0.92** |
| End to end: recall | 0.85 | **0.83** | 1.00 |
| Answer: invented citations | 0 | 0 | 0 |

- **Default misses end-to-end recall:** two questions use wording the rules parser does not know: a count written as a word ("two") and "most recent". The parser keeps those words as a topic, and nothing matches it.
- **v5 misses one fetch:** with a topic, v5 treats kind and time as soft hints (see Scope changes), so a "Java pages this week" question also returns JavaScript pages and an older page. The same soft hints are why v5 reaches full end-to-end recall.

### Known limitations

- **Words outside the parser's lists become topic words.** "give me 5 most recent things I've looked up today" keeps "list 5 things i've" as a topic, and "did I go on HBO" keeps "go hbo all" because HBO is not a known site.
- **No relevance cutoff by default.** A topic question always gets the ten best candidates, so Qwen rarely says "no": "did I search anything about airpods?" cites a search for an "escape pod code".
- **Category words** ("last movie", "latest show"): the model does not know that Netflix means movies.
- **Speed:** a topic question spends 10–13 s in `/ask` (the reranker scores up to about 500 candidates) and 2–7 s in `/answer` on an M-series MacBook.

## Scope changes since the proposal

- Only the rules parser was built. The LLM parser and the trained tagger were dropped for the retriever and reranker work, so the swap rule in `eval/pass_bars.toml` is not measured.
- The parser's reading is a soft hint whenever a topic is left and the reranker runs (`docs/decisions/05-final-model.md`); kind, time and site are exact filters only for short commands with no topic.
- The hand-written fixtures are 38 entries over Oct 29 – Nov 3 and 24 questions (12 dev, 12 held back), smaller than the proposal's 300 entries over 14 days and 80 questions, so every expected answer could be worked out and reviewed by hand.

## Privacy

- Permissions: `history`, `sidePanel`, `storage`, `favicon`. Host permissions: `http://localhost:8000/*` (the backend) and `<all_urls>` (to read page text).
- Everything is stored in a local SQLite file (`data/breadcrumbs.db`), and all inference runs locally.
- Only synthetic seed data is committed. Real-history results are reported as aggregates.

## Team

| Name | Responsibility |
| --- | --- |
| Daniel Lam | Chrome extension, ingestion and history sync, SQLite database, vector index, executor, deletion, verifier, side panel UI, eval harness |
| Aditya Ramaswamy | Rules parser, retriever and reranker training (synthetic training data, cross-encoder, LightGBM head), local LLM client and answer writer, model evaluation |

Shared: the Intent schema, the time-phrase rules, the seed history contents, the expected answers, and the evaluation harness. Both partners used Claude Code agents for implementation, following the specs, plans and records in `docs/superpowers/` and the decisions in `docs/decisions/`.

## Starting point, dependencies and attribution

The project started from an empty repository (`07c112e`, tagged `start`); everything after it is our work, built on these libraries: Chrome Extensions API (Manifest V3), WXT, React, Tailwind CSS, Mozilla Readability, Python, FastAPI, Pydantic, Uvicorn, SQLite, sqlite-vec, sentence-transformers, Snowflake arctic-embed-l-v2.0, gte-reranker-modernbert-base, LightGBM, MLX-LM, Qwen3-4B-Instruct-2507, Hugging Face transformers and datasets (model track), pytest, Vitest, openapi-typescript, uv and Bun. The parser rules, executor, reranker features and training data, verifier, fixtures and evaluation harness are our own work.
