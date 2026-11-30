/** The "Searched" chip row: one chip per decision the parser made, so the reader sees how the question was read. */

import type { Intent } from './api/client';
import { rangeLabel, toRange, wholeLocalDays } from './timeLabel';

export type ChipKind = 'kind' | 'time' | 'site' | 'topic' | 'limit' | 'order';
export interface Chip {
  kind: ChipKind;
  label: string;
}

const KIND: Record<Intent['kind'], string> = { search: 'Searches', visit: 'Pages', any: 'Searches and pages' };
const ORDER: Record<Intent['order'], string> = {
  recent: 'Newest first',
  oldest: 'Oldest first',
  frequent: 'Most visited first',
  relevance: 'Best match first',
};

/** Kind, time, site, topic, limit, order; site, topic and limit only when the parser set them. */
export function searchChips(intent: Intent, tz: string): Chip[] {
  const range = toRange(intent.time_range);
  const label = rangeLabel(range, tz);
  const time = range === null ? 'Any time' : wholeLocalDays(range, tz) === 1 ? `${label} · all day` : label;
  const chips: Chip[] = [
    { kind: 'kind', label: KIND[intent.kind] },
    { kind: 'time', label: time },
  ];
  // A site ending in "." means the name with any TLD ("amazon."), so drop the dot when showing it.
  if (intent.site) chips.push({ kind: 'site', label: intent.site.replace(/\.$/, '') });
  if (intent.topic) chips.push({ kind: 'topic', label: `“${intent.topic}”` });
  if (intent.limit) chips.push({ kind: 'limit', label: `Top ${intent.limit}` });
  chips.push({ kind: 'order', label: ORDER[intent.order] });
  return chips;
}
