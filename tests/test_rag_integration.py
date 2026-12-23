import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from backend.main import app
from backend.rag.embeddings import DIMENSIONS
from backend.rag.exceptions import EmbeddingUnavailable, QueryTooLong
from backend.rag.repository import RagRepository
from backend.rag.router import get_embedding_provider

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MADA_RUN_DB_TESTS") != "1",
        reason="Set MADA_RUN_DB_TESTS=1 to test a real PostgreSQL database",
    ),
]


class TestProvider:
    __test__ = False
    model_id = "test-topics"

    def embed(self, texts, kind):
        if kind == "query" and len(texts[0].split()) > 512:
            raise QueryTooLong()
        return [
            [float("рыб" in text), float("рыб" not in text)] + [0.0] * (DIMENSIONS - 2)
            for text in texts
        ]


@pytest.fixture
def rag(isolated_documents):
    client, (first, other), _, connect = isolated_documents
    provider = TestProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: provider
    try:
        yield client, first, other, connect, provider
    finally:
        app.dependency_overrides.pop(get_embedding_provider)


def upload(client, project, content, document=None):
    suffix = f"/{document}/versions" if document else ""
    response = client.post(
        f"/projects/{project}/documents{suffix}",
        files={"file": ("example.txt", content.encode())},
    )
    assert response.status_code == 201
    return response.json()


def index(client, project, version):
    return client.post(f"/projects/{project}/rag/versions/{version}/index")


def search(client, project, versions, query="где живут рыбы?", **options):
    return client.post(
        f"/projects/{project}/rag/search",
        json={"version_ids": versions, "query": query, **options},
    )


def test_search_ranking_scope_and_source_locators(rag):
    client, project, other, connect, provider = rag
    fish = upload(client, project, "Река\nВ реке водятся рыбы.")
    latest = upload(client, project, "Морские рыбы", fish["document_id"])
    cats = upload(client, project, "Коты спят весь день")
    foreign = upload(client, other, "Аквариумные рыбы")
    for owner, version in (
        (project, fish),
        (project, latest),
        (project, cats),
        (other, foreign),
    ):
        assert index(client, owner, version["id"]).status_code == 200

    selected = [cats["id"], fish["id"], fish["id"]]
    response = search(client, project, selected)
    assert response.status_code == 200
    body = response.json()
    assert body["unindexed_version_ids"] == []
    assert [hit["version_id"] for hit in body["hits"]] == [fish["id"], cats["id"]]
    assert [hit["similarity"] for hit in body["hits"]] == pytest.approx([1.0, 0.0])
    hit = body["hits"][0]
    assert hit["document_id"] == fish["document_id"]
    assert hit["content"] == "Река\nВ реке водятся рыбы."
    assert hit["source_locator"]["line_start"] == 1
    assert hit["source_locator"]["line_end"] == 2
    with connect() as db:
        (locator,) = db.execute(
            "SELECT source_locator FROM document_chunks WHERE id = %s",
            (hit["chunk_id"],),
        ).fetchone()
    assert hit["source_locator"] == locator
    assert len(search(client, project, selected, limit=1).json()["hits"]) == 1
    assert (
        search(client, project, [cats["id"]], min_similarity=0.5).json()["hits"] == []
    )
    assert search(client, project, [fish["id"], foreign["id"]]).status_code == 404
    assert search(client, other, [fish["id"]]).status_code == 404
    assert search(client, project, [str(uuid4())]).status_code == 404
    assert index(client, other, fish["id"]).status_code == 404
    provider.model_id = "other-space"
    assert search(client, project, [fish["id"]]).json()["unindexed_version_ids"] == [
        fish["id"]
    ]


def test_incomplete_index_and_invalid_queries(rag, monkeypatch):
    client, project, _, connect, provider = rag
    ready = upload(client, project, "рыбы")
    partial = upload(client, project, "Рыбы плавают. " * 100)
    assert partial["chunk_count"] > 1
    assert index(client, project, ready["id"]).status_code == 200
    with connect() as db:
        db.execute(
            """INSERT INTO chunk_embeddings (chunk_id, model_id, embedding)
               SELECT id, %s, %s::vector FROM document_chunks
               WHERE version_id = %s AND chunk_number = 1""",
            (provider.model_id, str([1.0] + [0.0] * (DIMENSIONS - 1)), partial["id"]),
        )
    assert search(client, project, [], query="рыбы").status_code == 422
    assert search(client, project, [ready["id"]], query="  \r\n").status_code == 422
    assert search(client, project, [ready["id"]], query="x " * 513).status_code == 422
    mixed = search(client, project, [partial["id"], ready["id"]]).json()
    assert [hit["version_id"] for hit in mixed["hits"]] == [ready["id"]]
    assert mixed["unindexed_version_ids"] == [partial["id"]]

    def unavailable(*args):
        raise EmbeddingUnavailable()

    monkeypatch.setattr(provider, "embed", unavailable)
    assert search(client, project, [ready["id"]]).status_code == 503
    assert index(client, project, partial["id"]).status_code == 503
    assert search(client, project, [partial["id"]]).json() == {
        "model_id": provider.model_id,
        "hits": [],
        "unindexed_version_ids": [partial["id"]],
    }


def test_concurrent_reindexing_is_atomic_and_retryable(rag, monkeypatch):
    client, project, _, connect, provider = rag
    version = upload(client, project, "рыбы " * 400)
    version_id, expected = version["id"], version["chunk_count"]
    assert expected > 1

    def count():
        with connect() as db:
            return db.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0]

    original_store = RagRepository.store

    def fail_after_first_write(repository, model_id, vectors):
        original_store(repository, model_id, vectors[:1])
        raise psycopg.OperationalError("simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(RagRepository, "store", fail_after_first_write)
        assert index(client, project, version_id).status_code == 503
        assert count() == 0

    barrier = Barrier(2, timeout=10)
    original_embed = provider.embed

    def concurrent_embed(texts, kind):
        barrier.wait()
        return original_embed(texts, kind)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(provider, "embed", concurrent_embed)
        futures = [pool.submit(index, client, project, version_id) for _ in range(2)]
        for future in futures:
            response = future.result()
            assert response.status_code == 200
            assert response.json()["indexed_chunks"] == expected
    assert count() == expected
    assert index(client, project, version_id).json()["indexed_chunks"] == expected
    assert count() == expected

    with monkeypatch.context() as patch:
        patch.setattr(RagRepository, "store", fail_after_first_write)
        assert index(client, project, version_id).status_code == 503
    result = search(client, project, [version_id]).json()
    assert result["unindexed_version_ids"] == []
    assert len(result["hits"]) == expected
    assert count() == expected


def test_version_with_missing_chunks_cannot_be_indexed(rag):
    client, project, _, connect, _ = rag
    version = upload(client, project, "рыбы")
    with connect() as db:
        db.execute(
            "DELETE FROM document_chunks WHERE version_id = %s", (version["id"],)
        )
    assert index(client, project, version["id"]).status_code == 409
