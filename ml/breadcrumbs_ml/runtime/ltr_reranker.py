"""The single rerank step with a LightGBM lambdarank head (approach 2, "ltr-fusion").

One call to score() runs ONE cross-encoder pass over the candidates, computes the time and history
features (breadcrumbs_ml.ltr.features) with that score as one of them, and returns LightGBM's
score as the final score. Nothing re-sorts the list. With `min_ce`, a candidate whose cross-encoder score is
below it gets None (unrelated to the question; the executor drops it). The cutoff is on the cross-encoder
alone, so recency or visit counts can never make an unrelated page look like an answer.

Export layout, ml/models/reranker/<version>/:
    reranker.json  {"version": ..., "features": "ltr", "cross_encoder": "<path to a CrossEncoder export>",
                    "pool": {...executor pool settings}, "min_ce": <optional relevance cutoff>,
                    "min_host_sim": <with min_ce, a page whose site the question names stays>}
    ltr.txt        LightGBM booster
    ltr.json       {"features": [...names in column order], "floor": <no-answer floor on this score>}

"""

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.ports import RerankCandidate
from breadcrumbs_ml.ltr.features import NAMES, featurize


class LTRReranker:
    def __init__(self, name: str, cross_encoder: Any, booster: Any, features: list[str], floor: float | None,
                 min_ce: float | None = None, min_host_sim: float | None = None) -> None:
        self.name = name
        self.cross_encoder = cross_encoder
        self.booster = booster
        self.cols = [NAMES.index(f) for f in features]
        self.floor = floor
        self.min_ce = min_ce
        self.min_host_sim = min_host_sim  # with min_ce: a page whose site the question names is relevant anyway
        self.last_timing: dict[str, float] = {}
        self.pool: dict[str, int] = {}  # executor candidate-pool settings, from reranker.json

    @classmethod
    def load(cls, path: Path, cfg: dict) -> "LTRReranker":
        import lightgbm as lgb

        from breadcrumbs_ml.runtime.reranker import load_reranker

        ce_path = Path(cfg["cross_encoder"])
        if not ce_path.is_absolute():
            ce_path = (path / ce_path).resolve() if (path / ce_path).exists() else ce_path
        head = json.loads((path / "ltr.json").read_text())
        booster = lgb.Booster(model_file=str(path / "ltr.txt"))
        rr = cls(cfg.get("version", path.name), load_reranker(str(ce_path)), booster, head["features"], head.get("floor"),
                 cfg.get("min_ce"), cfg.get("min_host_sim"))
        rr.pool = cfg.get("pool", {})
        return rr

    def score(self, question: str, candidates: list[RerankCandidate], now: datetime, tz: str) -> list[float | None]:
        if not candidates:
            return []
        t0 = time.perf_counter()
        ce = self.cross_encoder.score(question, candidates, now, tz)
        t1 = time.perf_counter()
        X_all = featurize(question, candidates, ce, now, tz)
        out = self.booster.predict(X_all[:, self.cols], raw_score=True)  # the margin the floor was tuned on
        t2 = time.perf_counter()
        self.last_timing = {"cross_encoder_ms": (t1 - t0) * 1000, "features_lgbm_ms": (t2 - t1) * 1000}
        return [float(s) if ok else None for s, ok in zip(np.asarray(out), self._relevant(ce, X_all))]

    def _relevant(self, ce: list[float], X_all: np.ndarray) -> list[bool]:
        if self.min_ce is None:
            return [True] * len(ce)
        named = X_all[:, NAMES.index("host_sim")] >= self.min_host_sim if self.min_host_sim is not None else [False] * len(ce)
        return [c >= self.min_ce or bool(n) for c, n in zip(ce, named)]
