# Fixtures

**Everything in this folder is written by hand.** Coding agents do not edit it (`.claude/settings.json` denies it, and `scripts/check_fixture_hashes.py` fails the build if a file changes without `fixtures/HASHES` being regenerated in the same reviewed commit). After an intentional change, run `uv run python scripts/check_fixture_hashes.py --write` and commit `HASHES` with it.

## `seed_history.json`

A JSON list of entries. The seed loader (`uv run python -m app.seed --reset`) ingests all of them, then deletes the ones marked `deleted`.

```json
{
  "id": "s010",
  "kind": "search",
  "url": "https://www.google.com/search?q=cheap+flights+to+denver",
  "query": "cheap flights to denver",
  "title": "cheap flights to denver - Google Search",
  "visit_time": "2026-11-01T22:47:00-06:00",
  "text": null,
  "source": "seed",
  "deleted": false
}
```

- `id` is required and stable; expected answers refer to it. Use a readable scheme such as `sNNN` for searches and `vNNN` for visits.
- `kind` is `search` or `visit`. Searches need `query`. Visits may have `text` (main page text) or `null`.
- `visit_time` is ISO 8601 with the local UTC offset.

The synthetic history has 38 entries (19 searches and 19 visits) across five populated dates from Oct 29 through Nov 3 in `America/Chicago`, with Oct 31 empty. The evaluation clock is fixed at `2026-11-03T10:00:00-06:00`.

- Searches in both occurrences of the 1 a.m. hour on Nov 1 exercise the fall-back transition.
- Visits at 23:59 on Nov 1 and exactly midnight on Nov 2 exercise the local day boundary.
- One query repeats across days. Another repeats within six minutes.
- Java and JavaScript pages share vocabulary about maps and iteration order.
- Reddit visits include a subdomain, a deleted visit, and a look-alike hostname.
- Searches exactly at the evaluation clock and 15 minutes later exercise the cutoff.

## `questions/dev/*.jsonl` and `questions/heldback/*.jsonl`

One question per line:

```json
{"id": "q001", "question": "What did I search 2 days ago?", "now": "2026-11-03T10:00:00-06:00", "tz": "America/Chicago", "expected_intent": {"kind": "search", "time_range": {"start": "2026-11-01T00:00:00-05:00", "end": "2026-11-02T00:00:00-06:00"}, "topic": null, "site": null, "limit": null, "order": "recent"}, "expected_ids": ["s010", "s009", "s008", "s007"], "tags": ["dst", "time-only"]}
```

- There are 24 questions in total, with 12 in dev and 12 held back.
- `expected_ids` is the exact set the executor must return for `expected_intent`. Use `[]` for no-match questions.
- `tags` mark the trap subset used by the swap rule: `java-javascript`, `last-n-vs-last-week`, `dst`, plus `no-match`.
- Use dev for tuning and reserve the held-back set for milestone evaluation. **Held-back questions are never shown to a coding agent.**

## Scope changes since the proposal

- The fixture set has 38 entries and 24 questions. The proposal called for about 300 entries over 14 days and about 80 questions. The smaller set keeps each expected answer practical to work out and review by hand.
