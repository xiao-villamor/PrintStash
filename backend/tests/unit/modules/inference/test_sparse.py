"""Sparse pooling must preserve document weights without admitting masked logits."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from printstash_core.inference import EmbeddingError

from app.modules.inference.manifest import SparseModelManifest, SparseTerm
from app.modules.inference.model_registry import require
from app.modules.inference.sparse import SparseNativeProvider


@pytest.fixture
def sparse_batch():
    manifest = require("splade-pp-en-v1").manifest.model_dump()
    manifest.update(
        vocabulary_size=6, max_tokens=3, max_terms=3, canary=manifest["canary"][:1]
    )
    provider = SparseNativeProvider.__new__(SparseNativeProvider)
    provider.manifest = SparseModelManifest.model_validate(manifest)
    provider.words = {1: "mount", 2: "lamp", 3: "bike", 4: "wheel", 5: "axle"}
    provider.bounds = Mock()
    encoded = [
        SimpleNamespace(ids=[1, 0, 2], attention_mask=[1, 0, 1], type_ids=[0, 0, 0]),
        SimpleNamespace(ids=[3], attention_mask=[1], type_ids=[0]),
        SimpleNamespace(ids=[0], attention_mask=[0], type_ids=[0]),
    ]
    provider.tokenizer = Mock()
    provider.tokenizer.encode_batch.side_effect = [
        [SimpleNamespace(ids=[1, 0, 2, 4]), *encoded[1:]],
        encoded,
    ]
    logits = np.zeros((3, 3, 6), dtype=np.float32)
    provider.model = Mock()
    provider.model.get_inputs.return_value = [SimpleNamespace(shape=[None, None])]
    provider.model.get_outputs.return_value = [SimpleNamespace(shape=[None, None, 6])]
    provider.model.run.return_value = [logits]
    return provider, logits


class TestSparseNativeProvider:
    def test_pools_visible_tokens_per_document(self, sparse_batch):
        provider, logits = sparse_batch
        logits[0, 0] = [0, 2, -2, -1, 0, 0]
        logits[0, 1] = 1000
        logits[0, 2] = [0, 1, 3, -2, 0, 0]
        logits[1, 0, 3] = 0.25
        logits[1, 1:] = 1000

        long, short, _ = provider.expand_many(["mount lamp wheel", "bike", "unknown"])

        assert long.terms == [
            SparseTerm(term="lamp", weight=float(np.log1p(np.float32(3)))),
            SparseTerm(term="mount", weight=float(np.log1p(np.float32(2)))),
        ]
        assert long.truncated
        assert short.terms == [
            SparseTerm(term="bike", weight=float(np.log1p(np.float32(0.25))))
        ]
        assert not short.truncated

    def test_ranks_eligible_terms_after_capping(self, sparse_batch):
        provider, logits = sparse_batch
        logits[0, 0] = [1e7, 1e6, 1e5, 2, 2, 2]

        result = provider.expand_many(["mount lamp wheel", "bike", "unknown"])

        assert result[0].terms == [
            SparseTerm(term="lamp", weight=10),
            SparseTerm(term="mount", weight=10),
            SparseTerm(term="axle", weight=float(np.log1p(np.float32(2)))),
        ]

    def test_returns_no_masked_terms(self, sparse_batch):
        provider, logits = sparse_batch
        logits[2] = 1000

        result = provider.expand_many(["mount lamp wheel", "bike", "unknown"])

        assert result[2].terms == []

    @pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
    @pytest.mark.parametrize(
        "row,token", [(0, 0), (0, 1), (1, 2)], ids=["visible", "masked", "padding"]
    )
    def test_rejects_nonfinite_logits(self, sparse_batch, row, token, value):
        provider, logits = sparse_batch
        logits[row, token, 1] = value

        with pytest.raises(EmbeddingError, match="embedding_output_invalid"):
            provider.expand_many(["mount lamp wheel", "bike", "unknown"])

    def test_rejects_empty_token_axis(self, sparse_batch):
        provider, logits = sparse_batch
        empty = SimpleNamespace(ids=[], attention_mask=[], type_ids=[])
        provider.tokenizer.encode_batch.side_effect = [[empty], [empty]]
        provider.model.run.return_value = [logits[:1, :0]]

        with pytest.raises(ValueError, match="zero-size array"):
            provider.expand_many([" "])
