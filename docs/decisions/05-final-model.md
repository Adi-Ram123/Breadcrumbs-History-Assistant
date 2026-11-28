# 05 — Final model (v5)

- **Date:** 2026-11-28. **Owner:** Aditya (built by an agent).
- **Serve:** `PARSER=rules`, `RERANKER=ml/models/reranker/ltr-v5` in `backend/.env` (candidate-pool settings come from
  the model's `reranker.json`).
- **Rebuild:** `ml/scripts/train_v5.sh` (synthetic data only), then `ml/scripts/train_head.py` (called by it).
- **Owner-history check:** `ml/scripts/real_history/make_questions.py` and `score.py` (local, aggregates only).

## How a question is answered

1. **Rules parser** (`ml/breadcrumbs_ml/runtime/parser_rules.py`): time phrases, site names, last / first / most, and
   searched / opened, resolved against `now` and the timezone.
2. **No topic left** (a short command such as "last reddit page" or "what did I search monday"): the executor filters
   exactly by time, site and kind and sorts by the order. No model runs.
3. **A topic left:** the fine-tuned snowflake retriever ranks the whole question; the generic pool adds the newest
   entries, a spread of each recent day, the first and last of older days, the newest visits of matching sites, and
   the parsed range and site (`asked_coverage`). The parse is a soft hint, not a filter, so a misread phrase cannot
   remove the answer; if a short command's exact filters find nothing, the question goes this way too.
4. **One rerank step:** the cross-encoder `ltrv5-ce-full` reads `title | url | facts` (text v5: kind, relative and
   calendar date, part of the day, visits, position in the day and part of the day, latest on site, inside / outside
   the asked time and site); LightGBM lambdarank combines its score with numeric facts. Long URLs are compacted so the
   facts fit in the 128-token window (real Google search URLs carry hundreds of characters of tracking parameters).
5. **Duplicate visits** (Chrome logs several per results page) are one run: visit counts count runs, one row per run.
6. **Answer:** the local Qwen model writes one or two sentences citing rows; rows it cites are shown first.

## Training data (synthetic history only)

- Fixed-style and varied-wording questions (local Qwen / Llama), plus 516 first / last order questions over whole
  windows and parts of the day (`build_varied`), with narrow single-answer labels.
- Every question is pooled through the app's own parser and executor, so training sees the serving candidates.
- Cross-fit cross-encoders (two page-month folds, purged of shared answer pages) give out-of-fold scores for the
  LightGBM head; the head is chosen on grouped CV of the September varied fold between two configs fixed in advance.

## Results

| | Owner's 140 short questions: R@1 / R@10 | Synthetic CV: R@1 / R@10 |
|---|---|---|
| **v5 (final)** | **0.79 / 0.84** | 0.83 / 0.94 |
| rules + `ltr-v4` (fallback) | 0.77 / 0.86 | 0.84 / 0.94 (previous head) |

Per type on the owner's questions (v5): day, weekday, today and last search 1.00; last <site> page 0.80; what did I
find about <word> 0.74; first / last page of a weekday 0.62; last video I watched 0.38.

## Known limits

- **Category words** ("last movie", "latest show"): the model does not know that Netflix means movies.
- **"Last video I watched":** the parser reads "video" as a generic word and returns the newest page of any kind;
  "last youtube video" works.
- **Words outside the parser's lists** (sites such as notion, times such as "this weekend") become topic words, so the
  model ranks them without an exact filter.
- **No relevance cutoff by default:** `LTRReranker` reads an optional `min_ce` / `min_host_sim` from `reranker.json`;
  unset, the app always shows its best matches. Tune it on synthetic dev before turning it on.

## Fallback

Branch `fallback-rules-v4` (f004cc2) with `ml/models/reranker/ltr-v4`; its settings are in
`ml/models/reranker/ltr-v4/APP_ENV.txt`.
