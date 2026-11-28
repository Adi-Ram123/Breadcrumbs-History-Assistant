"""Cross-fitted cross-encoder scores for the train pools.

split: for each fold model, write the pools of the questions it never trained on (its heldout_ids.txt) to
       <out>/<pools name>/pools.jsonl, so only those are scored.
merge: put the fold models' scores back in the full pools' candidate order as one <name>.npy; questions that no
       fold held out (no_answer pools) take the full model's scores.

usage:
  uv run python -m breadcrumbs_ml.ltr.crossfit split --pools data/ltr/gen/train --fold-dir data/train/ltrtd-f0 --out data/ltr/cf/f0
  uv run python -m breadcrumbs_ml.ltr.crossfit merge --pools data/ltr/gen/train --parts data/ltr/cf/f0/train:M0 data/ltr/cf/f1/train:M1 \
      [--full M] --name ltrtd-cf
"""

import argparse
import json
from pathlib import Path

import numpy as np


def split(pools: Path, fold_dir: Path | None, out: Path) -> None:
    """fold_dir None: the no_answer questions (never in a CE training group), for the full model."""
    if fold_dir is None:
        keep = {json.loads(x)["id"] for x in (pools / "pools.jsonl").read_text().splitlines() if json.loads(x)["type"] == "no_answer"}
    else:
        keep = set((fold_dir / "heldout_ids.txt").read_text().split())
    d = out / pools.name
    d.mkdir(parents=True, exist_ok=True)
    lines = [x for x in (pools / "pools.jsonl").read_text().splitlines() if json.loads(x)["id"] in keep]
    (d / "pools.jsonl").write_text("".join(x + "\n" for x in lines))
    print(f"{len(lines)} held-out questions -> {d}")


def merge(pools: Path, parts: list[str], full: str | None, name: str) -> None:
    got: dict[str, np.ndarray] = {}
    for spec in parts:
        d, _, model = spec.rpartition(":")
        d = Path(d)
        s = np.load(d / "scores" / f"{model}.npy")
        i = 0
        for x in (d / "pools.jsonl").read_text().splitlines():
            q = json.loads(x)
            n = len(q["cands"])
            assert q["id"] not in got, f"{q['id']} held out twice"
            got[q["id"]] = s[i : i + n]
            i += n
    fs = np.load(pools / "scores" / f"{full}.npy") if full else None
    out, i, miss = [], 0, 0
    for x in (pools / "pools.jsonl").read_text().splitlines():
        q = json.loads(x)
        n = len(q["cands"])
        if q["id"] in got:
            out.append(got[q["id"]])
        else:
            assert fs is not None and q["type"] == "no_answer", f"{q['id']} has no held-out score"
            out.append(fs[i : i + n])
            miss += 1
        i += n
    np.save(pools / "scores" / f"{name}.npy", np.concatenate(out).astype(np.float32))
    print(f"merged {len(got)} held-out + {miss} full-model questions -> {pools}/scores/{name}.npy")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["split", "merge"])
    ap.add_argument("--pools", type=Path, required=True)
    ap.add_argument("--fold-dir", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--parts", nargs="*", default=[])
    ap.add_argument("--full")
    ap.add_argument("--name")
    a = ap.parse_args()
    split(a.pools, a.fold_dir, a.out) if a.cmd == "split" else merge(a.pools, a.parts, a.full, a.name)


if __name__ == "__main__":
    main()
