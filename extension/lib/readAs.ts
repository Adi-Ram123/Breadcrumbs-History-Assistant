/** The diagnostics view of the time range. */

import type { Intent } from './api/client';
import { toRange } from './timeLabel';
import { localParts } from './zoned';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function zoneAbbr(ms: number, tz: string): string {
  const part = new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'short' })
    .formatToParts(ms)
    .find((p) => p.type === 'timeZoneName');
  return part?.value ?? tz;
}

function stamp(ms: number, tz: string): string {
  const p = localParts(ms, tz);
  const hh = String(p.hour).padStart(2, '0');
  const mm = String(p.minute).padStart(2, '0');
  return `${MONTHS[p.month - 1]} ${p.day} ${hh}:${mm}`;
}

/** "Oct 31 00:00 → Nov 1 00:00 CDT", or one abbreviation per end when they differ. "—" with no range. */
export function diagTimeRange(intent: Intent, tz: string): string {
  const range = toRange(intent.time_range);
  if (!range) return '—';
  const a = zoneAbbr(range.startMs, tz);
  const b = zoneAbbr(range.endMs, tz);
  if (a === b) return `${stamp(range.startMs, tz)} → ${stamp(range.endMs, tz)} ${b}`;
  return `${stamp(range.startMs, tz)} ${a} → ${stamp(range.endMs, tz)} ${b}`;
}
