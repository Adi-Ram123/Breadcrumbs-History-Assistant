"""Debugging evidence for the stuck-sync bug (docs/debugging/2026-11-30-sync-watermark.md).

Replays the order in which the extension's old sync sent visits (Chrome lists the newest page first) from a COPY
of the browser's History file, cuts it into 500-entry batches, and reports how many entries of each batch reached
the backend database. Prints counts only, never URLs or titles.

  cp "$HOME/Library/Application Support/<Browser>/Default/History" /tmp/History-copy
  uv run python scripts/debug/sync_replay.py /tmp/History-copy data/<db>.db <watermark ms>
"""

import sqlite3
import sys
from urllib.parse import urlparse

SKIP_HOSTS = {"localhost", "127.0.0.1", "[::1]", "accounts.google.com"}  # extension/lib/url.ts
RELOAD = 8  # Chrome's core transition type for a reload, which the extension does not count


def chrome_ms(t: int) -> int:
    """Chrome stores microseconds since 1601-01-01."""
    return t // 1000 - 11_644_473_600_000


def sent_order(history: sqlite3.Connection, since_ms: int) -> list[tuple[str, int]]:
    """(url, visit ms at second precision) in the order the old sync posted them."""
    since_chrome = (since_ms + 11_644_473_600_000) * 1000
    urls = history.execute("select id, url from urls where last_visit_time >= ? order by last_visit_time desc",
                           (since_chrome,)).fetchall()
    out = []
    for uid, url in urls:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or (p.hostname or "") in SKIP_HOSTS:
            continue
        for (t,) in history.execute("select visit_time from visits where url = ? and (transition & 255) != ?",
                                    (uid, RELOAD)):
            ms = chrome_ms(t)
            if ms >= since_ms:
                out.append((url, ms - ms % 1000))  # the extension sends visit times to the second
    return out


def main() -> None:
    history_path, db_path, since_ms = sys.argv[1], sys.argv[2], int(sys.argv[3])
    history = sqlite3.connect(f"file:{history_path}?mode=ro", uri=True)
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    sent = sent_order(history, since_ms)
    print(f"entries the sync sends: {len(sent)} in {-(-len(sent) // 500)} batches of 500")
    stored = set(db.execute("select url, visit_time_ms from entries where visit_time_ms >= ?", (since_ms - 1000,)))
    for b in range(0, len(sent), 500):
        batch = sent[b:b + 500]
        print(f"batch {b // 500 + 1:2d}: {sum(x in stored for x in batch):3d}/{len(batch)} in the database")


if __name__ == "__main__":
    main()
