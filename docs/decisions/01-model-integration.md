# 01: Retriever, reranker and answer writer integration (app plan, step 1)

- **Date:** 2026-11-26
- **Owner:** Aditya (built by an agent, to be confirmed)
- **Request:** step 1 of the Breadcrumbs app plan: plug the fine-tuned first stage and a reranker into the app, and give the answer writer the top 10 entries with visit times.
- **Commit:** see `git log --grep "integration"` on branch model-integration
- **Acceptance command:** `uv run pytest`
- **Observed:**
  - First stage: research `exp_first-stage-mxbai` (seed 0) exported to `ml/models/retriever/mxbai-ft-fs1-v1/` (dim 1024, CLS pooling, query prompt on questions only). Smoke test: the right page scored 0.695 cosine against 0.083 for a distractor.
  - Reranker: any CrossEncoder path via `RERANKER=`; stock `gte-reranker-modernbert-base` scores 2 candidates in 0.06 s on CPU.
  - LLM: Qwen3-4B-Instruct-2507 4-bit through MLX-LM in-process, greedy, with live/record/replay.
- **Decided (proposed for Q&A items 1, 3, 4, 6; changes Daniel's contracts, so confirm with him):**
  1. LLM runtime: MLX-LM in-process (Q&A 1); model Qwen3-4B-Instruct-2507 4-bit, no thinking mode (Q&A 2).
  2. The retriever embeds the existing chunks: `title | url` first, then page-text chunks; max_seq_length 256 (trained at 64 on `title | url`) (Q&A 3).
  3. `vec_chunks` dimension becomes 1024 (Q&A 4); the backend re-embeds when `EMBEDDER` points at the export.
  4. Answer writer: `{"text", "cited"}`; the prompt gets up to 10 entries with id, local visit time, kind and title (or query), never URLs or page text. Invalid JSON raises, so the backend falls back to the template (Q&A 6).
  5. Backend: new `Reranker` port; executor keeps top `RERANK_K` (50) by cosine plus the `RERANK_RECENT` (20) newest entries, and the reranker orders them with history facts (visit count, opened from a search within 10 min). `MIN_TOPIC_SCORE` applies only without a reranker.
- **Remaining limitation:** clicks and time on page are not stored by the backend, so they are not features yet. The answer prompt has no `now`, so the model reads absolute dates rather than "yesterday".
