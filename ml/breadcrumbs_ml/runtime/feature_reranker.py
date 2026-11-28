"""Option 2: history features as data.

The cross-encoder reads (question, `title | url`) as usual. Its first-token vector from the
last layer and the feature vector (breadcrumbs_ml.runtime.reranker.feature_vector) go into
one small layer, whose output is added to the cross-encoder's own logit:

    score = ce_logit + head([pooled ; features])

The head's last layer starts at zero, so an untrained head scores exactly like the
cross-encoder. Backbone and head are trained together (training/train_reranker.py).
Because the pooled vector also encodes the question's words, the head can learn that
"yesterday" goes with about one day since the visit. A new feature is one more number.

Export layout (ml/models/reranker/<version>/): the backbone's save_pretrained files,
head.pt, and reranker.json with "features": "data", "n_features", "head_hidden".
"""

from datetime import datetime
from pathlib import Path
from typing import Any

from app.ports import RerankCandidate
from breadcrumbs_ml.runtime.reranker import N_FEATURES, doc_text, feature_vector


def build_module(backbone: Any, n_features: int = N_FEATURES, hidden: int = 256, pool_norm: bool = True):
    import torch
    from torch import nn

    class FeatureScorer(nn.Module):
        def __init__(self):
            super().__init__()
            self.backbone = backbone
            size = backbone.config.hidden_size
            # Some backbones (ModernBERT) record hidden states before their final norm, where the
            # vector's norm is ~40 and swamps the ~1-sized features; normalize it first.
            self.pool_norm = nn.LayerNorm(size, elementwise_affine=False) if pool_norm else nn.Identity()
            self.head = nn.Sequential(nn.Linear(size + n_features, hidden), nn.GELU(), nn.Linear(hidden, 1))
            nn.init.zeros_(self.head[2].weight)
            nn.init.zeros_(self.head[2].bias)

        def forward(self, features: "torch.Tensor", **enc):
            out = self.backbone(**enc, output_hidden_states=True)
            logit = out.logits.view(-1)
            pooled = self.pool_norm(out.hidden_states[-1][:, 0])
            extra = self.head(torch.cat([pooled, features.to(pooled.dtype)], dim=-1)).view(-1)
            return logit + extra

    return FeatureScorer()


def pick_device() -> str:
    import os

    import torch

    if os.environ.get("BREADCRUMBS_DEVICE"):
        return os.environ["BREADCRUMBS_DEVICE"]

    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


class FeatureReranker:
    def __init__(self, module: Any, tokenizer: Any, cfg: dict[str, Any], device: str = "cpu") -> None:
        self.name = cfg.get("version", "feature-reranker")
        self.features = "data"
        self.max_length = int(cfg.get("max_length", 256))
        self.batch_size = int(cfg.get("batch_size", 32))
        self.module = module
        self.tokenizer = tokenizer
        self.device = device

    @classmethod
    def load(cls, path: Path, cfg: dict[str, Any], device: str | None = None) -> "FeatureReranker":
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        device = device or pick_device()
        backbone = AutoModelForSequenceClassification.from_pretrained(path, local_files_only=True)
        module = build_module(backbone, int(cfg.get("n_features", N_FEATURES)), int(cfg.get("head_hidden", 256)),
                              bool(cfg.get("pool_norm", False)))
        module.head.load_state_dict(torch.load(Path(path) / "head.pt", map_location="cpu"))
        module.to(device).eval()
        return cls(module, AutoTokenizer.from_pretrained(path, local_files_only=True), cfg, device)

    def score(self, question: str, candidates: list[RerankCandidate], now: datetime, tz: str) -> list[float]:
        import torch

        out: list[float] = []
        for i in range(0, len(candidates), self.batch_size):
            batch = candidates[i : i + self.batch_size]
            enc = self.tokenizer(
                [question] * len(batch), [doc_text(c) for c in batch], padding=True, truncation=True,
                max_length=self.max_length, return_tensors="pt",
            ).to(self.device)
            feats = torch.tensor([feature_vector(c, now, tz) for c in batch], device=self.device)
            with torch.no_grad():
                out += self.module(feats, **enc).float().cpu().tolist()
        return out
