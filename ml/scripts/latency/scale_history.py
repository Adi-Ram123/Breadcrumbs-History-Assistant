"""Make a larger history for latency tests by repeating an existing one at earlier dates.

Each copy is the whole history shifted back by `--gap-days` (longer than the history's span, so copies don't
overlap), with new entry ids. Copies keep their page_id / query, so they reuse the existing chunks and vectors:
nothing is re-embedded. Use it for timing only, not for accuracy (every page appears `copies + 1` times).

usage: uv run python ml/scripts/latency/scale_history.py SRC.db OUT.db --copies 6 --gap-days 179
"""

import argparse
import shutil
import sqlite3

ap = argparse.ArgumentParser()
ap.add_argument("src")
ap.add_argument("out")
ap.add_argument("--copies", type=int, default=6)
ap.add_argument("--gap-days", type=int, default=179)
a = ap.parse_args()

shutil.copyfile(a.src, a.out)
conn = sqlite3.connect(a.out)
lo, hi = conn.execute("select min(visit_time_ms), max(visit_time_ms) from entries").fetchone()
gap_ms = a.gap_days * 86_400_000
if hi - lo >= gap_ms:
    raise SystemExit(f"--gap-days {a.gap_days} is shorter than the history's span ({(hi - lo) / 86_400_000:.0f} days)")
conn.execute("create temp table base as select * from entries")
for n in range(1, a.copies + 1):
    conn.execute(
        "insert into entries (id, kind, url, query, title, visit_time_ms, page_id, source) "
        "select id || ?, kind, url, query, title, visit_time_ms - ?, page_id, source from base",
        (f"_c{n}", n * gap_ms),
    )
conn.commit()
total, visits = conn.execute("select count(*), sum(kind = 'visit') from entries").fetchone()
print(f"{a.out}: {total} entries ({visits} visits)")
