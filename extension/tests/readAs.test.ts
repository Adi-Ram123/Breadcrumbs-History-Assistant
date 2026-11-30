import { describe, expect, it } from 'vitest';
import type { Intent } from '../lib/api/client';
import { diagTimeRange } from '../lib/readAs';

const TZ = 'America/Chicago';
const sat = { start: '2026-10-31T00:00:00-05:00', end: '2026-11-01T00:00:00-05:00' };
const week = { start: '2026-10-26T00:00:00-05:00', end: '2026-11-02T00:00:00-06:00' };

describe('diagTimeRange', () => {
  it('one zone abbreviation when both ends share it', () => {
    expect(diagTimeRange({ kind: 'search', time_range: sat } as Intent, TZ)).toBe('Oct 31 00:00 → Nov 1 00:00 CDT');
  });
  it('an abbreviation per end across a DST change', () => {
    expect(diagTimeRange({ kind: 'visit', time_range: week } as Intent, TZ)).toBe('Oct 26 00:00 CDT → Nov 2 00:00 CST');
  });
  it('no range', () => {
    expect(diagTimeRange({ kind: 'any', time_range: null } as Intent, TZ)).toBe('—');
  });
});
