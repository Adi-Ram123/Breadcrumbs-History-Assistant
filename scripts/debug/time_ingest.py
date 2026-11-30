"""Debugging evidence: time one 500-entry /ingest batch of new pages on a throwaway DB copy.

  uv run python scripts/debug/time_ingest.py <copy of a v5 database>
"""
import sqlite3, sys, time
from datetime import datetime, timezone, timedelta
sys.path.insert(0, "backend")
import sqlite_vec
from app.index.store import upsert_entries
from app.schemas.ingest import IngestEntry
from breadcrumbs_ml.runtime.embedder import load_embedder

db = sys.argv[1]
conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
conn.enable_load_extension(True); sqlite_vec.load(conn); conn.enable_load_extension(False)
titles = [r[0] or "page" for r in conn.execute("select title from entries where kind='visit' order by visit_time_ms desc limit 500")]
emb = load_embedder("ml/models/retriever/snowflake-ft-first-stage-snowflake")
emb.embed(["warm up"])
t0 = datetime(2026, 11, 30, 7, 0, tzinfo=timezone.utc)
batch = [IngestEntry(kind="visit", url=f"https://example.test/timing/{i}", title=f"{t} {i}",
                     visit_time=t0 + timedelta(seconds=i), source="backfill") for i, t in enumerate(titles)]
s = time.perf_counter(); upsert_entries(conn, batch, emb); print(f"500 new pages: {time.perf_counter()-s:.1f} s")
s = time.perf_counter(); upsert_entries(conn, batch, emb); print(f"same 500 again (already stored): {time.perf_counter()-s:.1f} s")
