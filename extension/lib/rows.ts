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
 * Visible: the top 3 in rank order, plus any cited row below them (still in rank order), so rows never
 * move when the answer lands. Hidden: every other row, in rank order.
 */
export function splitRows(results: Result[], cited: string[]): { visible: Result[]; hidden: Result[] } {
  const citedSet = new Set(cited);
  const show = (r: Result, i: number) => i < 3 || citedSet.has(r.id);
  return { visible: results.filter(show), hidden: results.filter((r, i) => !show(r, i)) };
}
