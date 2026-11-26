"""Export a sentence-transformers first stage to ml/models/retriever/<version>/ with a retriever.json.

Model-agnostic: dim, pooling, max length and the query prompt are read from the checkpoint
(config_sentence_transformers.json "prompts", 1_Pooling/config.json).

usage: uv run python ml/scripts/export_retriever.py --src DIR [--version NAME] [--max-seq-length 256]
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def describe(src: Path) -> dict:
    st = json.loads((src / "config_sentence_transformers.json").read_text())
    prompts = st.get("prompts") or {}
    pool_dir = next((p for p in sorted(src.glob("*_Pooling"))), None)
    pool = json.loads((pool_dir / "config.json").read_text()) if pool_dir else {}
    mode = next((k[len("pooling_mode_"):].replace("_tokens", "").replace("_token", "") for k, v in pool.items()
                 if k.startswith("pooling_mode_") and v is True), pool.get("pooling_mode", "unknown"))
    dim = pool.get("embedding_dimension") or pool.get("word_embedding_dimension")
    info = {}
    if (src / "training_info.json").exists():
        info = json.loads((src / "training_info.json").read_text())
    base = info.get("base_model") or json.loads((src / "config.json").read_text()).get("_name_or_path", "")
    modules = json.loads((src / "modules.json").read_text())
    normalize = any("Normalize" in m.get("type", "") for m in modules)
    return {"base_model": base, "dim": int(dim), "pooling": mode, "query_prompt": prompts.get("query", ""),
            "document_prompt": prompts.get("document") or prompts.get("passage") or "",
            "model_normalizes": normalize}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--version")
    ap.add_argument("--max-seq-length", type=int, default=256)
    args = ap.parse_args()
    src = args.src.resolve()
    d = describe(src)
    short = d["base_model"].split("/")[-1].split("-")[0] or src.name
    version = args.version or f"{short}-ft-{src.name.removeprefix('exp_')}"
    out = REPO_ROOT / "ml" / "models" / "retriever" / version
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    cfg = {"version": version, **d, "max_seq_length": args.max_seq_length, "normalize": True, "source": str(src)}
    (out / "retriever.json").write_text(json.dumps(cfg, indent=2) + "\n")
    print(out)
    print(json.dumps(cfg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
