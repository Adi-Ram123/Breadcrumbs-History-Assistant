"""Candidate pools and cached cross-encoder scores for training and tuning the LTR head.

pools: runs each question through app.executor.execute exactly as the app does (first stage top k +
       recent + the generic time coverage), capturing the candidates the rerank
       step receives. CPU only. Writes <out>/pools.jsonl (one question per line, with its candidates).
score: scores every (question, candidate) pair with one cross-encoder, exactly as the runtime
       reranker would (same page text), and caches them to <out>/scores/<model>.npy (flat, in
       pools.jsonl order). GPU.

usage:
  uv run python -m breadcrumbs_ml.ltr.data pools --questions data/questions/synth/train.jsonl --per-type 250 --out data/ltr/train
  uv run python -m breadcrumbs_ml.ltr.data score --pools data/ltr/train --model ml/models/reranker/X [--limit 20]
"""

import argparse
import json
import random
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import numpy as np

from app.ports import RerankCandidate

POOL_K, POOL_RECENT = 50, 20


class Capture:
    """A Reranker that records the candidates and scores nothing, to see the exact rerank pool."""

    name = "capture"

    def __init__(self) -> None:
        self.cands: list[RerankCandidate] = []

    def score(self, question, candidates, now, tz):
        self.cands = list(candidates)
        return [0.0] * len(candidates)


def read_pools(path: Path) -> list[dict]:
    out = []
    for line in (path / "pools.jsonl").read_text().splitlines():
        q = json.loads(line)
        q["cands"] = [RerankCandidate(**c) for c in q["cands"]]
        out.append(q)
    return out


def cmd_pools(args) -> None:
    from app.db.connection import connect
    from app.executor import execute
    from app.registry import build_embedder, build_parser
    from breadcrumbs_ml.eval.app_eval import db_for, fast, load_questions

    qs = load_questions(args.questions)
    if args.ids_from:
        keep = {json.loads(x)["id"] for x in (args.ids_from / "pools.jsonl").read_text().splitlines()}
        qs = [q for q in qs if q["id"] in keep]
    if args.per_type:
        by = defaultdict(list)
        for q in qs:
            by[q["type"]].append(q)
        rng = random.Random(0)
        qs = [q for t in sorted(by) if t != "no_answer" or args.keep_no_answer for q in rng.sample(by[t], min(args.per_type, len(by[t])))]
    if args.only_month:
        qs = [q for q in qs if q["now"][:7] == args.only_month]
    parser = build_parser(args.parser)
    emb = build_embedder(args.embedder)
    conn = fast(connect(db_for(args.db, emb)))
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    by_rule = 0
    with (args.out / "pools.jsonl").open("w") as f:
        for i, q in enumerate(qs):
            now = datetime.fromisoformat(q["now"])
            tz = q.get("tz", "America/Chicago")
            # the app's own parser first: its filters (time, site, kind) cut the candidates before the reranker,
            # and a question with no topic left is answered by the filters and the order alone (no reranker),
            # so it is not a reranker training question
            intent = parser.parse(q["question"], now, tz)
            if not intent.topic:
                by_rule += 1
                continue
            cap = Capture()
            execute(conn, intent.model_copy(update={"limit": 10}), emb, tz,
                    reranker=cap, now=now, question=q["question"], rerank_k=args.k, rerank_recent=POOL_RECENT,
                    rerank_cover_days=args.cover_days, rerank_cover_per_day=args.cover_per_day,
                    rerank_cover_far_days=args.cover_far_days, rerank_cover_far_per_day=args.cover_far_per_day,
                    rerank_host_top=args.host_top, rerank_host_per=args.host_per)
            rec = {k: q.get(k) for k in ("id", "type", "question", "now", "tz", "expected_ids", "range", "narrow", "narrow_ids", "order", "site", "writer")}
            rec["cands"] = [asdict(c) for c in cap.cands]
            rec["intent"] = intent.model_dump(mode="json")
            f.write(json.dumps(rec) + "\n")
            if i % 200 == 0:
                print(f"{i}/{len(qs)} {time.time() - t0:.0f}s", flush=True)
    print(f"done {len(qs)} questions in {time.time() - t0:.0f}s; {by_rule} answered by the parser alone (skipped)")


def cmd_score(args) -> None:
    from breadcrumbs_ml.runtime.reranker import load_reranker

    pools = read_pools(args.pools)
    if args.limit:
        pools = pools[: args.limit]
    rr = load_reranker(str(args.model))
    known: dict[tuple[str, str], float] = {}
    for old in args.reuse:  # earlier pools scored by the same model: only new (question, candidate) pairs are scored
        f = old / "scores" / f"{args.model.name}.npy"
        if f.exists():
            flat, i = np.load(f), 0
            for q in read_pools(old):
                for c in q["cands"]:
                    known[(q["id"], c.id)] = float(flat[i])
                    i += 1
    need = [(qi, ci) for qi, q in enumerate(pools) for ci, c in enumerate(q["cands"]) if (q["id"], c.id) not in known]
    texts = [(pools[qi]["question"], rr.page_text(pools[qi]["cands"][ci], datetime.fromisoformat(pools[qi]["now"]), pools[qi]["tz"]))
             for qi, ci in need]
    print(f"{len(need)} new pairs, {sum(len(q['cands']) for q in pools) - len(need)} reused")
    t0 = time.time()
    model = rr._get()
    new_scores = model.predict(texts, batch_size=args.batch_size, show_progress_bar=False).astype(float) if texts else []
    got = {need[j]: float(v) for j, v in enumerate(new_scores)}
    scores = [known[(q["id"], c.id)] if (qi, ci) not in got else got[(qi, ci)]
              for qi, q in enumerate(pools) for ci, c in enumerate(q["cands"])]
    dt = time.time() - t0
    print(f"{len(texts)} pairs in {dt:.0f}s ({len(texts) / max(dt, 1e-9):.0f}/s)")
    if not args.limit:
        (args.pools / "scores").mkdir(exist_ok=True)
        np.save(args.pools / "scores" / f"{args.model.name}{args.suffix}.npy", np.asarray(scores, dtype=np.float32))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pools")
    p.add_argument("--db", type=Path, default=Path("data/private/synth/history.db"))
    p.add_argument("--questions", type=Path, required=True)
    p.add_argument("--parser", default="rules", help="the app's PARSER: rules (filters + order) or stub (topic only)")
    p.add_argument("--embedder", default="ml/models/retriever/snowflake-ft-first-stage-snowflake")
    p.add_argument("--per-type", type=int, default=0, help="sample this many questions per type (0: all)")
    p.add_argument("--keep-no-answer", action="store_true")
    p.add_argument("--only-month", default="", help="YYYY-MM: keep only questions whose now is in that month")
    p.add_argument("--k", type=int, default=POOL_K)
    p.add_argument("--cover-days", type=int, default=0)
    p.add_argument("--cover-per-day", type=int, default=0)
    p.add_argument("--cover-far-days", type=int, default=0)
    p.add_argument("--cover-far-per-day", type=int, default=0)
    p.add_argument("--host-top", type=int, default=0)
    p.add_argument("--host-per", type=int, default=0)
    p.add_argument("--ids-from", type=Path, help="only the questions in this pools dir (same sample)")
    p.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("score")
    s.add_argument("--pools", type=Path, required=True)
    s.add_argument("--model", type=Path, required=True)
    s.add_argument("--batch-size", type=int, default=64)
    s.add_argument("--limit", type=int, default=0, help="score only the first N questions (memory test), no cache")
    s.add_argument("--reuse", type=Path, nargs="*", default=[], help="pools dirs already scored by this model")
    s.add_argument("--suffix", default="", help="score file suffix, e.g. -fp16-128 for an inference-setting variant")
    args = ap.parse_args()
    {"pools": cmd_pools, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
