"""Import the user's Chrome history into the app, locally, through the app's own /ingest route.

Everything stays on this machine. The script copies Chrome's History SQLite file into
data/private/ (Chrome keeps it locked while running), then posts every visit to POST /ingest
in-process, with the same rules as the extension's backfill (lib/url.ts, lib/ingest.ts):
http(s) only, no localhost or accounts.google.com, Google /search?q= visits become searches,
reloads do not count. No page text: Chrome's file does not store it.

It also writes data/private/chrome_visits.jsonl with Chrome's extras (transition, referring
visit, time on page), which the app does not store, for training re-finding events.

usage:
  uv run python ml/scripts/import_chrome_history.py [--history PATH] [--db data/breadcrumbs.db] \
      [--embedder ml/models/retriever/mxbai-ft-fs1-v1] [--profile Default]

macOS protects ~/Library/Application Support/Google/Chrome; the terminal needs Full Disk Access
(System Settings > Privacy & Security), or copy the file yourself and pass --history.
"""

import argparse
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
PRIVATE = REPO_ROOT / "data" / "private"
CHROME = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
EPOCH_1601 = datetime(1601, 1, 1, tzinfo=timezone.utc)

SKIP_HOSTS = {"localhost", "127.0.0.1", "[::1]", "accounts.google.com"}
RELOAD = 8  # Chrome core transition type
CORE_NAMES = {0: "link", 1: "typed", 2: "auto_bookmark", 3: "auto_subframe", 4: "manual_subframe",
              5: "generated", 6: "auto_toplevel", 7: "form_submit", 8: "reload", 9: "keyword", 10: "keyword_generated"}


def chrome_time(us: int) -> datetime:
    return EPOCH_1601 + timedelta(microseconds=us)


def ingestible(url: str) -> bool:
    u = urlparse(url)
    return u.scheme in ("http", "https") and (u.hostname or "") not in SKIP_HOSTS


GOOGLE_HOST = re.compile(r"(^|\.)google\.[a-z.]+$")


def google_query(url: str) -> str | None:
    """Same rule as extension/lib/url.ts extractGoogleQuery."""
    u = urlparse(url)
    if not GOOGLE_HOST.search(u.hostname or "") or u.path != "/search":
        return None
    q = (parse_qs(u.query).get("q") or [""])[0].strip()
    return q or None


def read_visits(history: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{history}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select v.id, v.visit_time, v.from_visit, v.transition, v.visit_duration, u.url, u.title "
        "from visits v join urls u on u.id = v.url order by v.visit_time"
    ).fetchall()
    con.close()
    by_id = {r["id"]: r for r in rows}
    out = []
    for r in rows:
        core = r["transition"] & 0xFF
        if core == RELOAD or not ingestible(r["url"]):
            continue
        ref = by_id.get(r["from_visit"])
        out.append(
            {
                "chrome_visit_id": r["id"],
                "url": r["url"],
                "title": r["title"] or "",
                "visit_time": chrome_time(r["visit_time"]).astimezone().isoformat(),
                "query": google_query(r["url"]),
                "transition": CORE_NAMES.get(core, str(core)),
                "from_url": ref["url"] if ref else None,
                "duration_s": round((r["visit_duration"] or 0) / 1e6, 1),
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--history", type=Path, help="a Chrome History file (copied first)")
    ap.add_argument("--visits-jsonl", type=Path, help="ingest this visits file instead of reading Chrome")
    ap.add_argument("--profile", default="Default")
    ap.add_argument("--db", type=Path, default=REPO_ROOT / "data" / "breadcrumbs.db")
    ap.add_argument("--embedder", default="ml/models/retriever/mxbai-ft-fs1-v1")
    ap.add_argument("--batch", type=int, default=500)
    args = ap.parse_args()

    if args.visits_jsonl:
        visits = [json.loads(line) for line in args.visits_jsonl.read_text().splitlines() if line.strip()]
    else:
        src = args.history or CHROME / args.profile / "History"
        PRIVATE.mkdir(parents=True, exist_ok=True)
        copy = PRIVATE / "chrome_History"
        if src.resolve() != copy.resolve():
            shutil.copy2(src, copy)
        visits = read_visits(copy)
        with (PRIVATE / "chrome_visits.jsonl").open("w") as f:
            for v in visits:
                f.write(json.dumps(v) + "\n")
        print(f"{len(visits)} visits read from a local copy of {src.name}")

    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    settings = Settings(db_path=args.db, embedder=args.embedder, llm_mode="off", reranker="off")
    with TestClient(create_app(settings)) as client:
        for i in range(0, len(visits), args.batch):
            entries = [
                {
                    "kind": "search" if v["query"] else "visit",
                    "url": v["url"],
                    "query": v["query"],
                    "title": v["title"],
                    "visit_time": v["visit_time"],
                    "text": None,
                    "source": "backfill",
                }
                for v in visits[i : i + args.batch]
            ]
            r = client.post("/ingest", json={"entries": entries})
            r.raise_for_status()
            print(f"ingested {min(i + args.batch, len(visits))}/{len(visits)}", flush=True)
        print(client.get("/health").json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
