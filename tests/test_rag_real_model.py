import os

import pytest

from backend.rag.e5 import E5Provider
from backend.rag.embeddings import checked_embeddings

pytestmark = pytest.mark.skipif(
    os.environ.get("MADA_RUN_MODEL_TESTS") != "1",
    reason="Set MADA_RUN_MODEL_TESTS=1 to download and test the actual E5 model",
)


def test_real_e5_ranks_russian_passages():
    provider = E5Provider()
    passages = [
        "Северное сияние возникает при взаимодействии солнечного ветра "
        "с атмосферой Земли.",
        "Для яблочного пирога нужно нарезать яблоки и смешать муку с сахаром.",
        "Космическое излучение измеряют с помощью детекторов на орбитальной станции.",
    ]
    queries = ["Как образуется полярное сияние?", "Как приготовить выпечку с яблоками?"]
    vectors = checked_embeddings(provider, passages, "passage")
    for expected, query in enumerate(checked_embeddings(provider, queries, "query")):
        scores = [
            sum(a * b for a, b in zip(query, vector, strict=True)) for vector in vectors
        ]
        assert max(range(len(scores)), key=scores.__getitem__) == expected

    # Exercise the actual tokenizer on a passage longer than the model context.
    checked_embeddings(provider, ["начало " * 700 + "важное заключение"], "passage")
