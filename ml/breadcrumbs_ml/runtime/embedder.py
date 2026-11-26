"""Fine-tuned retriever loader. Implements app.ports.Embedder.

A retriever export lives in ml/models/retriever/<version>/ with a retriever.json:
{"version", "base_model", "dim", "max_seq_length", "pooling", "normalize",
"query_prompt"?, "document_prompt"?}, written by ml/scripts/export_retriever.py for any model.
Point the backend at it with EMBEDDER=<that path> in backend/.env.
Changing "version" makes the backend re-embed every chunk.

Pages are embedded as plain text. Questions go through `embed_query`, which adds
the query prompt the model was trained with (mxbai: "Represent this sentence for
searching relevant passages: "). The executor calls it via app.ports.embed_query.
"""

import json
from pathlib import Path
from typing import Any

from app.ports import Embedder

REQUIRED = ("version", "dim")


def read_retriever_json(path: str | Path) -> dict[str, Any]:
    cfg = json.loads((Path(path) / "retriever.json").read_text())
    missing = [k for k in REQUIRED if k not in cfg]
    if missing:
        raise ValueError(f"retriever.json in {path} is missing {missing}")
    return cfg


class SentenceTransformerEmbedder:
    """A sentence-transformers export. The model loads on first use, not at import."""

    def __init__(self, path: str | Path, cfg: dict[str, Any], model: Any = None) -> None:
        self.path = str(path)
        self.name = cfg.get("name", cfg["version"])
        self.version = cfg["version"]
        self.dim = int(cfg["dim"])
        self.max_seq_length = int(cfg.get("max_seq_length", 256))
        self.normalize = bool(cfg.get("normalize", True))
        self.query_prompt = cfg.get("query_prompt", "")
        self.document_prompt = cfg.get("document_prompt", "")
        self._model = model

    def _get(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            import os

            device = os.environ.get("BREADCRUMBS_DEVICE") or None  # None: sentence-transformers picks
            self._model = SentenceTransformer(self.path, local_files_only=True, device=device)
            self._model.max_seq_length = self.max_seq_length
        return self._model

    def _encode(self, texts: list[str], prompt: str) -> list[list[float]]:
        if not texts:
            return []
        vecs = self._get().encode(
            list(texts), prompt=prompt or None, normalize_embeddings=self.normalize, batch_size=32
        )
        return [list(map(float, v)) for v in vecs]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts, self.document_prompt)

    def embed_query(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts, self.query_prompt)


def load_embedder(path: str) -> Embedder:
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        p = Path(__file__).resolve().parents[3] / path  # relative to the repo root
    return SentenceTransformerEmbedder(p, read_retriever_json(p))
