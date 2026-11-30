# Debugging story: "Sync history now" stuck on Nov 3

- **Date:** 2026-11-30. **Area:** extension history sync (Daniel). **Fix:** commit `32d12d6`.
- **Evidence scripts:** `scripts/debug/sync_replay.py`, `scripts/debug/time_ingest.py`. They print counts only, no history.

## Symptom

After four weeks without the side panel open, clicking **⋯ → Sync history now** did nothing visible: the menu kept
showing the last sync as Nov 3, and questions about late November found nothing.

## How the cause was narrowed down

1. **Was anything sent?** The backend log showed every `POST /ingest` answered `200`, and the database held visits up
   to the minute of the click. So the sync ran and the backend stored what it got.
2. **Why did the label not move?** The label shows the sync watermark (`lastSyncedMs` in `chrome.storage.local`).
   Reading the extension's storage showed it was still `2026-11-03 15:58`. `syncHistory` saved the watermark only
   after the last batch of a run, so no run had reached the end.
3. **Where did runs stop?** `sync_replay.py` rebuilt the exact send order from a copy of the browser's History file:
   17,853 visits in 36 batches of 500. Batches 1–34 were in the database, batch 35 partly, batch 36 not at all. The
   backend logged no failed request, so the run stopped on the extension side (most likely the browser shutting the
   MV3 service worker down mid-run; not confirmed, as the worker's console was not captured).
4. **Ruled out: a slow backend.** `time_ingest.py` timed one 500-entry batch of new pages at 4.6 s, so a whole run is
   about a minute of embedding, far from any time limit by itself.
5. **Why it got worse every day:** each run restarted from Nov 3, so every day added more visits to a run that never
   finished, and all of its progress was thrown away each time.

## Fix

`extension/lib/sync.ts` now sends visits oldest first and moves the watermark to each accepted batch's newest visit,
so a run that stops partway keeps its progress and the next run resumes there. A complete run still ends by setting
the watermark to the run's start.

## Check

- Test `keeps the progress of a run that stops partway, oldest visits first` in `extension/tests/sync.test.ts`: fails
  before the fix (the run posts newest first and keeps nothing), passes after.
- In the real browser after reloading the extension: the watermark was written 38 times (once per batch, then the run
  start) and now reads Nov 30; `sync_replay.py` shows batches 35 and 36 in the database.
