"""Option 2 head and the training-time R@1 (no downloads: a tiny random BERT built from a config)."""

import pytest

torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")
pytest.importorskip("pandas")  # train_reranker needs the train group: uv sync --all-packages --group train

from breadcrumbs_ml.runtime.feature_reranker import build_module  # noqa: E402
from breadcrumbs_ml.training.train_reranker import recall_at_1  # noqa: E402


def tiny_backbone():
    cfg = transformers.BertConfig(vocab_size=50, hidden_size=16, num_hidden_layers=1, num_attention_heads=2,
                                  intermediate_size=32, num_labels=1)
    return transformers.BertForSequenceClassification(cfg)


def enc(n):
    return {"input_ids": torch.randint(0, 50, (n, 5)), "attention_mask": torch.ones(n, 5, dtype=torch.long)}


def test_untrained_head_scores_like_backbone():
    torch.manual_seed(0)
    m = build_module(tiny_backbone(), n_features=3).eval()
    e = enc(4)
    with torch.no_grad():
        assert torch.allclose(m(torch.rand(4, 3), **e), m.backbone(**e).logits.view(-1))


def test_pooled_vector_is_normalized_before_head():
    torch.manual_seed(0)
    m = build_module(tiny_backbone(), n_features=3).eval()
    x = torch.randn(4, 16) * 40 + 7
    y = m.pool_norm(x)
    assert torch.allclose(y.mean(-1), torch.zeros(4), atol=1e-5)
    assert torch.allclose(y.std(-1, unbiased=False), torch.ones(4), atol=1e-3)
    assert isinstance(build_module(tiny_backbone(), 3, pool_norm=False).pool_norm, torch.nn.Identity)


class TieScorer:
    """Scores every candidate the same, like a text-only model on the same page at two times."""

    def __init__(self):
        self.module = torch.nn.Linear(1, 1)

    def __call__(self, groups):
        return torch.zeros(sum(len(g["cands"]) for g in groups))


def test_recall_at_1_counts_ties_as_misses():
    groups = [{"cands": [0, 1, 2]}, {"cands": [0, 1]}]
    assert recall_at_1(TieScorer(), groups) == 0.0
