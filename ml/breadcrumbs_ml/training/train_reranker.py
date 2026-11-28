"""Fine-tune a cross-encoder reranker with history features (app plan, step 2).

--features text  Option 1: features written into the page text, plain cross-encoder.
--features data  Option 2: pooled vector + feature vector into a small head, trained jointly.
--features none  the same training without features (control).

Data: parquet rows from build_synthetic.py or ltr.ce_groups (one row per candidate,
grouped by "group", label 1 for the target). Loss: softmax cross-entropy over each group,
so the target must beat the same page at the wrong time and look-alikes at the right time.

usage: uv run python -m breadcrumbs_ml.training.train_reranker --base PATH --data DIR \
           --features text --version NAME [--init PATH] [--epochs 1]
"""

import argparse
import json
import math
import random
import shutil
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

from app.ports import RerankCandidate
from breadcrumbs_ml.runtime.feature_reranker import build_module, pick_device
from breadcrumbs_ml.runtime.reranker import FEATURE_TEXT, N_FEATURES, doc_text, feature_vector

REPO_ROOT = Path(__file__).resolve().parents[3]


def candidate(r) -> RerankCandidate:
    return RerankCandidate(
        id=str(getattr(r, "id", "")), kind=r.kind, title=r.title, url=r.url,
        query=getattr(r, "query", None) if isinstance(getattr(r, "query", None), str) else None,
        visit_time_ms=int(r.visit_time_ms), visit_count=int(r.visit_count), from_search=bool(r.from_search),
        day_rank=_opt(getattr(r, "day_rank", None), int), latest_on_site=_opt(getattr(r, "latest_on_site", None), bool),
        day_left=_opt(getattr(r, "day_left", None), int), part_rank=_opt(getattr(r, "part_rank", None), int),
        part_left=_opt(getattr(r, "part_left", None), int),
        in_range=_opt(getattr(r, "in_range", None), bool), range_rank=_opt(getattr(r, "range_rank", None), int),
        range_left=_opt(getattr(r, "range_left", None), int), site_match=_opt(getattr(r, "site_match", None), bool),
        kind_match=_opt(getattr(r, "kind_match", None), bool),
    )


def _opt(v, cast):
    """Optional parquet value: None and NaN stay None (rows built without order facts)."""
    return None if v is None or (isinstance(v, float) and v != v) else cast(v)


def load_groups(path: Path, max_cands: int, rng: random.Random) -> list[dict]:
    df = pd.read_parquet(path)
    groups = []
    for _, g in df.groupby("group", sort=False):
        pos = g[g.label == 1]
        if pos.empty:
            continue
        negs = g[g.label == 0]
        negs = negs.sample(n=min(len(negs), max_cands - 1), random_state=rng.randint(0, 10**6))
        rows = list(pos.head(1).itertuples()) + list(negs.itertuples())
        first = rows[0]
        groups.append({"question": first.question, "now": datetime.fromisoformat(first.now), "tz": first.tz,
                       "cands": [candidate(r) for r in rows]})
    return groups


class Scorer:
    def __init__(self, base: str, features: str, max_length: int, device: str, head_hidden: int = 256,
                 text_format: str = "v1"):
        self.features, self.max_length, self.device = features, max_length, device
        self.feature_text = FEATURE_TEXT[text_format]
        self.tokenizer = AutoTokenizer.from_pretrained(base)
        backbone = AutoModelForSequenceClassification.from_pretrained(base, num_labels=1)
        self.module = build_module(backbone, N_FEATURES, head_hidden) if features == "data" else backbone
        self.module.to(device)

    def page(self, c, now, tz):
        return f"{doc_text(c)} | {self.feature_text(c, now, tz)}" if self.features == "text" else doc_text(c)

    def __call__(self, groups: list[dict]) -> torch.Tensor:
        qs, ds, fs = [], [], []
        for g in groups:
            for c in g["cands"]:
                qs.append(g["question"])
                ds.append(self.page(c, g["now"], g["tz"]))
                if self.features == "data":
                    fs.append(feature_vector(c, g["now"], g["tz"]))
        enc = self.tokenizer(qs, ds, padding=True, truncation=True, max_length=self.max_length,
                             return_tensors="pt").to(self.device)
        if self.features == "data":
            return self.module(torch.tensor(fs, device=self.device), **enc)
        return self.module(**enc).logits.view(-1)


def recall_at_1(scorer: Scorer, groups: list[dict], bs: int = 8) -> float:
    scorer.module.eval()
    hits = 0
    with torch.no_grad():
        for i in range(0, len(groups), bs):
            chunk = groups[i : i + bs]
            s = scorer(chunk).float().cpu()
            o = 0
            for g in chunk:
                n = len(g["cands"])
                x = s[o : o + n]  # the target is candidate 0; a tie counts as a miss (same page at a wrong time)
                hits += int(n == 1 or x[0] > x[1:].max())
                o += n
    scorer.module.train()
    return hits / max(len(groups), 1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="cross-encoder to start from (path or cached HF id)")
    ap.add_argument("--data", action="append", required=True,
                    help="repeat to mix datasets; DIR:N keeps a random N groups of DIR")
    ap.add_argument("--text-format", choices=sorted(FEATURE_TEXT), default="v1", help="feature text layout (text only)")
    ap.add_argument("--features", choices=["none", "text", "data"], required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--groups-per-batch", type=int, default=8)
    ap.add_argument("--max-cands", type=int, default=6)
    ap.add_argument("--micro-groups", type=int, default=0,
                    help="groups per forward/backward pass (gradient accumulation up to --groups-per-batch); 0 = all")
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--head-lr", type=float, default=1e-3)
    ap.add_argument("--max-length", type=int, default=128)
    ap.add_argument("--limit", type=int, default=0, help="use only this many training groups (smoke tests)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--log-every", type=int, default=200)
    ap.add_argument("--out-root", type=Path, default=REPO_ROOT / "ml" / "models" / "reranker")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    torch.manual_seed(args.seed)
    device = pick_device()
    groups = []
    for spec in args.data:
        d, _, n = spec.partition(":")
        gs = load_groups(Path(d) / "train.parquet", args.max_cands, rng)
        if n:
            gs = rng.sample(gs, min(int(n), len(gs)))
        groups += gs
    rng.shuffle(groups)
    if args.limit:
        groups = groups[: args.limit]
    val, train = groups[:300], groups[300:]
    scorer = Scorer(args.base, args.features, args.max_length, device, text_format=args.text_format)
    head = [p for n, p in scorer.module.named_parameters() if n.startswith("head.")]
    body = [p for n, p in scorer.module.named_parameters() if not n.startswith("head.")]
    opt = torch.optim.AdamW([{"params": body, "lr": args.lr}] + ([{"params": head, "lr": args.head_lr}] if head else []),
                            weight_decay=0.01)
    steps = math.ceil(len(train) * args.epochs / args.groups_per_batch)
    sched = get_linear_schedule_with_warmup(opt, int(0.05 * steps), steps)
    print(f"device={device} train_groups={len(train)} steps={steps} val_r1_before={recall_at_1(scorer, val):.3f}",
          flush=True)
    t0 = time.time()
    window: list[float] = []
    scorer.module.train()
    for step in range(steps):
        i = (step * args.groups_per_batch) % len(train)
        batch = train[i : i + args.groups_per_batch]
        total = 0.0
        micro = args.micro_groups or len(batch)
        for j in range(0, len(batch), micro):  # gradient accumulation: same effective batch, less memory
            part = batch[j : j + micro]
            scores = scorer(part)
            loss, o = 0.0, 0
            for g in part:
                n = len(g["cands"])
                loss = loss + torch.nn.functional.cross_entropy(scores[o : o + n].float().view(1, -1),
                                                                torch.zeros(1, dtype=torch.long, device=device))
                o += n
            (loss / len(batch)).backward()
            total += loss.item()
        loss = torch.tensor(total / len(batch))
        torch.nn.utils.clip_grad_norm_(scorer.module.parameters(), 1.0)
        opt.step()
        sched.step()
        opt.zero_grad()
        window.append(loss.item())
        if step % args.log_every == 0 or step == steps - 1:
            print(f"step {step}/{steps} loss {loss.item():.4f} mean {sum(window) / len(window):.4f} "
                  f"{time.time() - t0:.0f}s", flush=True)
            window = []
    val_r1 = recall_at_1(scorer, val)
    print(f"val_r1_after={val_r1:.3f} minutes={(time.time() - t0) / 60:.1f}", flush=True)

    out = args.out_root / args.version
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    backbone = scorer.module.backbone if args.features == "data" else scorer.module
    backbone.save_pretrained(out)
    scorer.tokenizer.save_pretrained(out)
    if args.features == "data":
        torch.save(scorer.module.head.state_dict(), out / "head.pt")
    cfg = {"version": args.version, "base_model": str(args.base), "features": args.features,
           "max_length": args.max_length, "text_format": args.text_format, "n_features": N_FEATURES, "head_hidden": 256, "pool_norm": True,
           "train_data": [str(d) for d in args.data], "val_r1": val_r1,
           "args": vars(args) | {"data": [str(d) for d in args.data]}}
    (out / "reranker.json").write_text(json.dumps(cfg, indent=1, default=str) + "\n")
    print("saved", out, flush=True)


if __name__ == "__main__":
    main()
