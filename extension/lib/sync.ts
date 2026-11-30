import type { PostResult } from './api/client';
import { type IngestEntry, toIngestEntry } from './ingest';
import { countedVisitTimes, type VisitLike } from './visits';

export type { PostResult };

const DAY_MS = 24 * 60 * 60 * 1000;

/** Chrome and storage access, injected so the sync logic is unit tested without Chrome. */
export interface SyncDeps {
  now(): number;
  searchHistory(startTime: number): Promise<{ url?: string; title?: string }[]>;
  getVisits(url: string): Promise<VisitLike[]>;
  post(entries: IngestEntry[]): Promise<PostResult>;
  getWatermark(): Promise<number | null>;
  setWatermark(ms: number): Promise<void>;
}

export interface SyncResult {
  posted: number;
  skipped: number;
  complete: boolean;
}

/**
 * Send every counted visit since the watermark (or the last `initialDays`) to the
 * backend, oldest first. After each batch is accepted or rejected the watermark moves
 * to that batch's newest visit, so a run that stops partway (backend down, or the
 * service worker shut down) keeps its progress and the next run resumes there.
 * A complete run sets it to the run's start. Re-sending a visit is harmless: ingest
 * is idempotent on (kind, url, visit time).
 */
export async function syncHistory(deps: SyncDeps, { initialDays = 90, batchSize = 500 } = {}): Promise<SyncResult> {
  const runStart = deps.now();
  const since = (await deps.getWatermark()) ?? runStart - initialDays * DAY_MS;

  const visits: { entry: IngestEntry; t: number }[] = [];
  for (const item of await deps.searchHistory(since)) {
    if (!item.url) continue;
    for (const t of countedVisitTimes(await deps.getVisits(item.url), since)) {
      const entry = toIngestEntry({ url: item.url, title: item.title ?? '', visitTime: new Date(t), source: 'backfill' });
      if (entry) visits.push({ entry, t });
    }
  }
  visits.sort((a, b) => a.t - b.t);
  const entries = visits.map((v) => v.entry);

  let posted = 0;
  let skipped = 0;
  for (let i = 0; i < entries.length; i += batchSize) {
    const batch = entries.slice(i, i + batchSize);
    const result = await deps.post(batch);
    if (result === 'failed') return { posted, skipped, complete: false };
    if (result === 'ok') {
      posted += batch.length;
    } else {
      // Rejected (4xx): one bad entry fails the whole batch, so retry entries one by one.
      for (const entry of batch) {
        const single = await deps.post([entry]);
        if (single === 'failed') return { posted, skipped, complete: false };
        if (single === 'ok') posted += 1;
        else skipped += 1;
      }
    }
    await deps.setWatermark(visits[i + batch.length - 1]!.t);
  }
  await deps.setWatermark(runStart);
  return { posted, skipped, complete: true };
}
