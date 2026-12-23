from math import hypot
from types import SimpleNamespace

import numpy as np
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers

from backend.rag.e5 import E5Encoder, E5Provider
from backend.rag.embeddings import DIMENSIONS, MAX_TOKENS, checked_embeddings
from backend.rag.exceptions import EmbeddingUnavailable, QueryTooLong

VOCAB = {
    token: index
    for index, token in enumerate(
        ("<s>", "</s>", "<pad>", "<unk>", "query", "passage", ":", "начало", "конец")
    )
}


class FakeSession:
    def __init__(self):
        self.batches = []

    def get_inputs(self):
        return [SimpleNamespace(name="token_type_ids")]

    def run(self, outputs, inputs):
        assert outputs == ["last_hidden_state"]
        ids = inputs["input_ids"]
        assert ids.shape[1] <= MAX_TOKENS
        assert not inputs["token_type_ids"].any()
        mask = inputs["attention_mask"].astype(bool)
        self.batches.extend(
            row[valid].tolist() for row, valid in zip(ids, mask, strict=True)
        )
        hidden = np.zeros((*ids.shape, DIMENSIONS))
        hidden[..., 0] = 1
        hidden[..., 1] = ids == VOCAB["конец"]
        hidden[..., 2] = ids == VOCAB["<pad>"]
        return [hidden]


@pytest.fixture
def encoder():
    tokenizer = Tokenizer(models.WordLevel(VOCAB, unk_token="<unk>"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    return E5Encoder(tokenizer, FakeSession())


def test_long_passage_keeps_all_tokens_and_normalizes(encoder):
    long = "начало " * 1021 + "конец"
    first, short = encoder.embed([long, "начало"], "passage")
    batches = encoder.session.batches
    assert len(batches) == 4
    for window in batches:
        assert window[:3] == [VOCAB["<s>"], VOCAB["passage"], VOCAB[":"]]
        assert window[-1] == VOCAB["</s>"]
    content = [token for window in batches[:3] for token in window[3:-1]]
    assert content == [VOCAB["начало"]] * 1021 + [VOCAB["конец"]]
    assert len(first) == len(short) == DIMENSIONS
    assert hypot(*first) == pytest.approx(1)
    assert hypot(*short) == pytest.approx(1)
    assert first[1] > 0
    assert short[1] == first[2] == short[2] == 0


def test_query_budget_includes_prefix_and_special_tokens(encoder):
    encoder.embed(["начало " * 508], "query")
    (window,) = encoder.session.batches
    assert window[:3] == [VOCAB["<s>"], VOCAB["query"], VOCAB[":"]]
    assert len(window) == MAX_TOKENS
    with pytest.raises(QueryTooLong):
        encoder.embed(["начало " * 509], "query")
    assert encoder.session.batches == [window]


@pytest.mark.parametrize(
    "vectors",
    [
        [],
        [[1.0]],
        [[0.0] * DIMENSIONS],
        [[float("nan")] * DIMENSIONS],
        [[2.0] * DIMENSIONS],
    ],
)
def test_invalid_provider_vectors_are_rejected(vectors):
    provider = SimpleNamespace(embed=lambda texts, kind: vectors)
    with pytest.raises(EmbeddingUnavailable):
        checked_embeddings(provider, ["query"], "query")


def test_model_loading_is_lazy_and_can_retry(encoder, monkeypatch):
    attempts = []

    def load():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("private details")
        return encoder

    provider = E5Provider()
    monkeypatch.setattr(provider, "_load", load)
    assert not attempts
    with pytest.raises(EmbeddingUnavailable, match="model is unavailable"):
        provider.embed(["начало"], "query")
    checked_embeddings(provider, ["начало"], "query")
    checked_embeddings(provider, ["конец"], "passage")
    assert len(attempts) == 2
