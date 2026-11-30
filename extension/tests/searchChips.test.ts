import { describe, expect, it } from 'vitest';
import type { Intent } from '../lib/api/client';
import { searchChips } from '../lib/searchChips';

const TZ = 'America/Chicago';
const sun = { start: '2026-11-29T00:00:00-06:00', end: '2026-11-30T00:00:00-06:00' };
const week = { start: '2026-11-23T00:00:00-06:00', end: '2026-11-30T00:00:00-06:00' };
const base = { limit: null, site: null, topic: null, time_range: null } as const;
const labels = (i: Intent) => searchChips(i, TZ).map((c) => `${c.kind}:${c.label}`);

describe('searchChips: one chip per decision the parser made', () => {
  it('kind, one whole day, topic and order (the "list 5 things" question)', () => {
    expect(labels({ ...base, kind: 'search', time_range: sun, topic: "list 5 things i've", order: 'recent' })).toEqual([
      'kind:Searches',
      'time:Sun, Nov 29 · all day',
      "topic:“list 5 things i've”",
      'order:Newest first',
    ]);
  });
  it('a week, a site, and best match order', () => {
    expect(labels({ ...base, kind: 'visit', time_range: week, site: 'hbo.com', order: 'relevance' })).toEqual([
      'kind:Pages',
      'time:Mon, Nov 23 – Sun, Nov 29',
      'site:hbo.com',
      'order:Best match first',
    ]);
  });
  it('any kind, any time, a site with any TLD, a limit, oldest and most visited orders', () => {
    expect(labels({ ...base, kind: 'any', site: 'amazon.', limit: 5, order: 'oldest' })).toEqual([
      'kind:Searches and pages',
      'time:Any time',
      'site:amazon',
      'limit:Top 5',
      'order:Oldest first',
    ]);
    expect(searchChips({ ...base, kind: 'visit', order: 'frequent' }, TZ).at(-1)!.label).toBe('Most visited first');
  });
});
