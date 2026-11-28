/** Row text and which rows show above the collapsible "Other likely results" list. */

import type { Result } from './api/client';

function parse(url: string): URL | null {
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

/** Host without "www.", or the input unchanged when it isn't a URL. Never throws. */
export function rowDomain(url: string): string {
  const u = parse(url);
  return u ? u.hostname.replace(/^www\./, '') : url;
}

/** Searches show their query; untitled pages show host and path. */
export function rowTitle(r: Result): string {
  if (r.kind === 'search' && r.query?.trim()) return r.query.trim();
  const title = r.title.trim();
  if (title) return title;
  const u = parse(r.url);
  if (!u) return r.url;
  const path = u.pathname === '/' ? '' : u.pathname;
  return `${u.hostname.replace(/^www\./, '')}${path}`;
}

/**
 * Visible: the cited rows in rank order, at most 3, or the top 3 when nothing is cited.
 * Hidden: every other row, in rank order.
 */
export function splitRows(results: Result[], cited: string[]): { visible: Result[]; hidden: Result[] } {
  const citedSet = new Set(cited);
  const pick = citedSet.size ? results.filter((r) => citedSet.has(r.id)).slice(0, 3) : results.slice(0, 3);
  const shown = new Set(pick);
  return { visible: pick, hidden: results.filter((r) => !shown.has(r)) };
}

/**
 * Display order once an answer is written: the cited rows in the order the answer cites them, then the
 * rest in rank order. Rows, chips and "Read as" all number by this order, so the answer's first source is 1.
 */
export function citedFirst(results: Result[], cited: string[]): Result[] {
  const byId = new Map(results.map((r) => [r.id, r]));
  const first = [...new Set(cited)].map((id) => byId.get(id)).filter((r): r is Result => r !== undefined);
  const firstSet = new Set(first);
  return [...first, ...results.filter((r) => !firstSet.has(r))];
}
