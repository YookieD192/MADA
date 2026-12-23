from collections.abc import Sequence
from math import hypot, isclose
from typing import Literal, Protocol

from backend.rag.exceptions import EmbeddingUnavailable

DIMENSIONS = 384
MAX_TOKENS = 512
BATCH_SIZE = 8
EmbeddingKind = Literal["query", "passage"]
Vector = list[float]


class EmbeddingProvider(Protocol):
    @property
    def model_id(self) -> str: ...

    def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[Vector]: ...


def checked_embeddings(
    provider: EmbeddingProvider, texts: Sequence[str], kind: EmbeddingKind
) -> list[Vector]:
    vectors = provider.embed(texts, kind)
    if len(vectors) != len(texts) or any(
        len(vector) != DIMENSIONS or not isclose(hypot(*vector), 1.0, abs_tol=1e-5)
        for vector in vectors
    ):
        raise EmbeddingUnavailable()
    return vectors
