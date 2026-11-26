"""Score the app's own retrieval path on questions about the user's real history (app plan, step 4).

Each question runs through app.executor.execute exactly as /ask does with the stub parser
(topic = the question, no time filter, relevance order, limit 10): first stage over the whole
DB, top `k` plus the `recent` newest entries, then the reranker. The DB is copied and
re-embedded for each embedder through the app's own ensure_embedder_version.

Questions: fixtures/questions/dev/*.jsonl (fields question, now, tz, expected_ids, optional
expected_intent.time_range).

Metrics: R@1, R@5 (any expected id), date acc (the top entry's visit is in the expected time
range), first-stage R@k (an expected entry's page or query is in the first stage's top k
entries), ms per question. Time-only questions add in_window_P@10, window_R@10 and chance_R@1
(see window_metrics). Every rate has a 95% bootstrap interval (`<name>_ci`).

usage: uv run python -m breadcrumbs_ml.eval.app_eval --db data/breadcrumbs.db --questions fixtures/questions/dev \
          --embedder minilm --embedder ml/models/retriever/X --reranker ml/models/reranker/Y --out data/results/app_dev.json
"""

import argparse
import json
import shutil
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from app.db.connection import connect, init_db
from app.executor import _topic_scores, execute
from app.index.store import ensure_embedder_version, entry_doc_id
from app.index.urls import entry_id
from app.registry import build_embedder
from app.schemas.intent import Intent
from breadcrumbs_ml.runtime.reranker import load_reranker

REPO_ROOT = Path(__file__).resolve().parents[3]


def load_questions(path: Path) -> list[dict]:
    if path.suffix == ".parquet":
        import pandas as pd

        df = pd.read_parquet(path)
        out = []
        for _, g in df.groupby("group", sort=False):
            t = g[g.label == 1].iloc[0]
            out.append({"question": t.question, "now": t.now, "tz": t.tz,
                        "expected_ids": [entry_id("visit", t.url, int(t.visit_time_ms))],
                        "range": [t.range_start, t.range_end]})
        return out
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    qs = [json.loads(line) for f in files for line in f.read_text().splitlines() if line.strip()]
    for q in qs:
        if "range" not in q:
            tr = (q.get("expected_intent") or {}).get("time_range")
            q["range"] = [tr["start"], tr["end"]] if tr else None
    return qs


def fast(conn):
    """Eval-only: a big page cache and mmap, so sqlite-vec's per-entry vector reads stop hitting pread
    (SQLite's default 2 MB cache on a ~28 MB DB). The app's own connections are unchanged."""
    conn.execute("PRAGMA cache_size=-1000000")
    conn.execute("PRAGMA mmap_size=1000000000")
    return conn


def db_for(src: Path, embedder) -> Path:
    dst = src.parent / f"eval_{embedder.version}.db"
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        shutil.copy2(src, dst)
    conn = fast(connect(dst))
    init_db(conn, embedder.dim)
    ensure_embedder_version(conn, embedder)
    conn.close()
    return dst


def run(conn, questions, embedder, reranker, k, recent, cover=(0, 0, 0, 0, 0, 0)) -> list[dict]:
    """One record per question: ranked ids, top score, first-stage rank of an expected entry, latency."""
    rows = conn.execute("select * from entries").fetchall()
    by_id = {r["id"]: r for r in rows}
    recs = []
    for q in questions:
        now = datetime.fromisoformat(q["now"])
        tz = q.get("tz", "America/Chicago")
        expected = set(q["expected_ids"])
        t0 = time.perf_counter()
        res = execute(conn, Intent(kind="any", topic=q["question"], order="relevance", limit=10), embedder, tz,
                      reranker=reranker, now=now, question=q["question"], rerank_k=k, rerank_recent=recent,
                      rerank_cover_days=cover[0], rerank_cover_per_day=cover[1],
                      rerank_cover_far_days=cover[2], rerank_cover_far_per_day=cover[3],
                      rerank_host_top=cover[4], rerank_host_per=cover[5])
        ms = (time.perf_counter() - t0) * 1000
        timing = dict(getattr(reranker, "last_timing", {}) or {})
        live = [r for r in rows if r["visit_time_ms"] <= now.timestamp() * 1000]
        scores = _topic_scores(conn, {entry_doc_id(r) for r in live}, q["question"], embedder)
        ranked = sorted(live, key=lambda r: (scores.get(entry_doc_id(r), -1.0), r["visit_time_ms"]), reverse=True)
        exp_docs = {entry_doc_id(by_id[e]) for e in expected if e in by_id}
        fs_rank = next((i for i, r in enumerate(ranked) if entry_doc_id(r) in exp_docs), None)
        newest = sorted(live, key=lambda r: r["visit_time_ms"], reverse=True)[:recent]
        in_pool = fs_rank is not None and fs_rank < k or bool(expected & {r["id"] for r in newest})
        zone = ZoneInfo(tz)
        days = {datetime.fromtimestamp(by_id[e]["visit_time_ms"] / 1000, zone).date() for e in expected if e in by_id}
        recs.append({"id": q.get("id"), "type": q.get("type", "dev"), "expected": sorted(expected),
                     "missing": sorted(e for e in expected if e not in by_id),
                     "ids": [r.id for r in res], "times": [r.visit_time.isoformat() for r in res],
                     "top_score": res[0].score if res else None, "range": q.get("range"),
                     "expected_days": sorted(str(d) for d in days), "tz": tz,
                     "window": q.get("window_ids"), "fs_rank": fs_rank, "in_pool": in_pool, "ms": ms, **timing})
    return recs


def bootstrap_ci(xs, n: int = 1000, seed: int = 0) -> list[float]:
    """95% percentile bootstrap interval of the mean of per-question values."""
    xs = np.asarray(xs, dtype=float)
    if len(xs) == 0:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    means = xs[rng.integers(0, len(xs), (n, len(xs)))].mean(1)
    return [round(float(np.percentile(means, 2.5)), 4), round(float(np.percentile(means, 97.5)), 4)]


def window_metrics(top: list[str], r: dict) -> dict:
    """Time-only questions. W = every entry in the true window, E = the accepted answers (W itself, or
    W narrowed by a page hint). in_window_P@10: share of the top 10 inside W. window_R@10: share of W
    (at most 10) in the top 10. chance_R@1: R@1 of a random entry from W, i.e. |E| / |W|."""
    w = set(r.get("window") or r["expected"])
    t = top[:10]
    return {"in_window_P@10": len(set(t) & w) / len(t) if t else 0.0,
            "window_R@10": len(set(t) & w) / min(10, len(w)) if w else 0.0,
            "chance_R@1": len(set(r["expected"]) & w) / len(w) if w else 0.0}


def metrics(recs: list[dict], tau: float | None, k: int, ci: bool = True) -> dict:
    """Per type and overall. Below `tau` the app answers "no match" (empty results). With `ci`, each
    rate also gets `<name>_ci`, a 95% bootstrap interval over the type's questions."""
    def shown(r):
        return [] if tau is not None and (r["top_score"] is None or r["top_score"] < tau) else r["ids"]

    groups = defaultdict(list)
    for r in recs:
        groups[r["type"]].append(r)
        if r["type"] != "no_answer":
            groups["all_answerable"].append(r)
    out = {}
    for typ, rs in groups.items():
        m, per = {"n": len(rs)}, {}
        top = [shown(r) for r in rs]
        if typ == "no_answer":
            per["no_answer_rate"] = [not t for t in top]
        else:
            per["R@1"] = [bool(t) and t[0] in r["expected"] for t, r in zip(top, rs)]
            per["R@5"] = [bool(set(t[:5]) & set(r["expected"])) for t, r in zip(top, rs)]
            m[f"first_stage_R@{k}"] = round(float(np.mean([r["fs_rank"] is not None and r["fs_rank"] < k for r in rs])), 4)
            m["pool_recall"] = round(float(np.mean([r["in_pool"] for r in rs])), 4)
            dated = [(t, r) for t, r in zip(top, rs) if r["range"]]
            if dated:
                acc = []
                for t, r in dated:
                    if not t:
                        acc.append(False)
                        continue
                    when = datetime.fromisoformat(r["times"][0])
                    lo, hi = (datetime.fromisoformat(x) for x in r["range"])
                    acc.append(lo <= when < hi)
                per["date_acc"] = acc
            if typ == "time_only":
                wm = [window_metrics(t, r) for t, r in zip(top, rs)]
                for name in wm[0] if wm else []:
                    per[name] = [x[name] for x in wm]
        for name, xs in per.items():
            m[name] = round(float(np.mean(xs)), 4)
            if ci:
                m[f"{name}_ci"] = bootstrap_ci(xs)
        m["ms_per_q"] = round(float(np.mean([r["ms"] for r in rs])), 1)
        for key in ("cross_encoder_ms", "features_lgbm_ms"):
            if all(key in r for r in rs):
                m[key] = round(float(np.mean([r[key] for r in rs])), 1)
        out[typ] = m
    return out


def tune_tau(recs: list[dict]) -> float | None:
    """Score floor that best separates no-answer questions from answerable ones (balanced accuracy)."""
    na = [r["top_score"] for r in recs if r["type"] == "no_answer" and r["top_score"] is not None]
    ok = [r["top_score"] for r in recs if r["type"] != "no_answer" and r["top_score"] is not None]
    if not na or not ok:
        return None
    best, best_acc = None, -1.0
    for t in sorted(set(na + ok)):
        acc = (np.mean([s < t for s in na]) + np.mean([s >= t for s in ok])) / 2
        if acc > best_acc:
            best, best_acc = t, acc
    return float(best)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=REPO_ROOT / "data" / "breadcrumbs.db")
    ap.add_argument("--questions", type=Path, default=REPO_ROOT / "fixtures" / "questions" / "dev")
    ap.add_argument("--tune-on", type=Path, help="questions to tune the no-answer floor on (e.g. dev); default: none")
    ap.add_argument("--embedder", action="append", required=True)
    ap.add_argument("--reranker", action="append", default=[])
    ap.add_argument("--k", type=int, default=50)
    ap.add_argument("--recent", type=int, default=20)
    ap.add_argument("--cover-days", type=int, default=0, help="generic time coverage: the last D local days")
    ap.add_argument("--cover-per-day", type=int, default=0, help="generic time coverage: M entries spread through each day")
    ap.add_argument("--cover-far-days", type=int, default=0, help="generic time coverage, far tier: out to this many days")
    ap.add_argument("--cover-far-per-day", type=int, default=0, help="generic time coverage, far tier: entries per day")
    ap.add_argument("--host-top", type=int, default=0, help="host expansion: sites of the top N by meaning")
    ap.add_argument("--host-per", type=int, default=0, help="host expansion: newest visits per site")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    for p in (args.questions, args.tune_on):
        if p is not None and "heldback" in str(p):
            raise SystemExit("held-back questions run only through eval/run.py at milestones")
    questions = load_questions(args.questions)
    tune = load_questions(args.tune_on) if args.tune_on else None
    results = []
    for e in args.embedder:
        emb = build_embedder(e)
        conn = fast(connect(db_for(args.db, emb)))
        for r in ["none"] + (args.reranker if e == args.embedder[-1] else []):
            rr = None if r == "none" else load_reranker(r)
            cover = (args.cover_days, args.cover_per_day, args.cover_far_days, args.cover_far_per_day, args.host_top, args.host_per)
            if getattr(rr, "floor", None) is not None:  # an LTR head ships its own floor, tuned when it was trained
                tau = rr.floor
            else:
                tau = tune_tau(run(conn, tune, emb, rr, args.k, args.recent, cover)) if tune and rr is not None else None
            recs = run(conn, questions, emb, rr, args.k, args.recent, cover)
            res = {"embedder": e, "reranker": r, "min_rerank_score": tau, "metrics": metrics(recs, tau, args.k)}
            results.append(res)
            print(json.dumps({"embedder": e, "reranker": r, "tau": tau, **res["metrics"].get("all_answerable", {})}), flush=True)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                (args.out.parent / f"{args.out.stem}.records").mkdir(exist_ok=True)
                name = f"{Path(e).name}__{Path(r).name}.jsonl"
                (args.out.parent / f"{args.out.stem}.records" / name).write_text("".join(json.dumps(x) + "\n" for x in recs))
        conn.close()
    if args.out:
        args.out.write_text(json.dumps(results, indent=1) + "\n")


if __name__ == "__main__":
    main()
