import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from backend.database import connect, load_database_config
from backend.documents import router, service
from backend.documents.config import DocumentSettings
from backend.documents.repository import DocumentRepository
from backend.documents.storage import FileDocumentStorage
from backend.main import app
from backend.migrations import migrate

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MADA_RUN_DB_TESTS") != "1",
        reason="Set MADA_RUN_DB_TESTS=1 to test a real PostgreSQL database",
    ),
]


@pytest.fixture
def isolated_documents(monkeypatch, tmp_path):
    db_config = load_database_config()
    schema = sql.Identifier(f"mada_test_{uuid4().hex}")
    with connect(db_config) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    storage = FileDocumentStorage(tmp_path / "originals")
    documents = service.DocumentService(DocumentSettings(tmp_path), storage)

    def connect_test(config):
        connection = connect(config)
        try:
            connection.execute(sql.SQL("SET search_path TO {}, public").format(schema))
            connection.commit()
        except Exception:
            connection.close()
            raise
        return connection

    monkeypatch.setattr(service, "connect", connect_test)
    app.dependency_overrides[router._service] = lambda: documents
    try:
        with connect_test(db_config) as db:
            assert migrate(db) == ["001_enable_pgvector", "002_documents"]
            assert migrate(db) == []
            projects = [
                db.execute(
                    "INSERT INTO projects (name) VALUES (%s) RETURNING id", (name,)
                ).fetchone()[0]
                for name in ("test_project", "other_project")
            ]
        with TestClient(app) as client:
            yield client, projects, storage, lambda: connect_test(db_config)
    finally:
        app.dependency_overrides.pop(router._service)
        with connect(db_config) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def test_document_versions_are_scoped_and_idempotent(isolated_documents):
    client, (first, other), storage, connection = isolated_documents
    base = f"/projects/{first}/documents"
    initial = client.post(base, files={"file": ("file.txt", b"first version")})
    assert initial.status_code == 201
    version = initial.json()
    document_id = version["document_id"]
    repeated = client.post(base, files={"file": ("renamed.txt", b"first version")})
    assert repeated.status_code == 200
    assert repeated.json() == version
    foreign_base = f"/projects/{other}/documents/{document_id}"
    assert client.get(foreign_base).status_code == 404
    assert client.get(foreign_base + "/versions").status_code == 404
    assert (
        client.post(
            foreign_base + "/versions", files={"file": ("file.txt", b"other project")}
        ).status_code
        == 404
    )

    history = f"{base}/{document_id}/versions"
    newer = client.post(history, files={"file": ("file.md", b"# Second version")})
    assert newer.status_code == 201
    assert newer.json()["version_number"] == 2
    assert (
        client.post(history, files={"file": ("old.txt", b"first version")}).json()
        == version
    )
    assert client.get(history).json() == [version, newer.json()]
    assert client.get(f"{base}/{document_id}").json()["latest_version"] == newer.json()
    assert len(client.get(base).json()) == 1
    assert client.get(f"/projects/{uuid4()}/documents").status_code == 404
    assert len(list(storage.root.iterdir())) == 2
    with connection() as db:
        content, locator = db.execute(
            "SELECT content, source_locator FROM document_chunks WHERE version_id = %s",
            (version["id"],),
        ).fetchone()
        assert content == "first version"
        assert (locator["line_start"], locator["line_end"]) == (1, 1)
        with pytest.raises(psycopg.Error, match="immutable"), db.transaction():
            db.execute("UPDATE document_versions SET original_filename = 'changed.txt'")


def test_concurrent_retries_create_one_version(isolated_documents):
    client, (project, _), storage, connection = isolated_documents
    base = f"/projects/{project}/documents"
    initial = client.post(base, files={"file": ("file.txt", b"original")}).json()
    history = f"{base}/{initial['document_id']}/versions"

    def upload():
        return client.post(history, files={"file": ("file.txt", b"updated")})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(upload)
        second = pool.submit(upload)
        responses = [first.result(), second.result()]
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json() == responses[1].json()
    with connection() as db:
        assert db.execute("SELECT count(*) FROM document_versions").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM document_chunks").fetchone() == (2,)
    assert len(list(storage.root.iterdir())) == 2


def test_failed_transactions_remove_original_and_metadata(
    isolated_documents, monkeypatch
):
    client, (project, _), storage, connection = isolated_documents
    base = f"/projects/{project}/documents"
    original_insert = DocumentRepository.insert_version

    def fail_after_writing(repository, *args):
        original_insert(repository, *args)
        raise psycopg.OperationalError("simulated SQL failure")

    with monkeypatch.context() as patch:
        patch.setattr(DocumentRepository, "insert_version", fail_after_writing)
        response = client.post(base, files={"file": ("file.txt", b"rollback")})
    assert response.status_code == 503
    assert list(storage.root.iterdir()) == []
    assert client.get(base).json() == []

    def cannot_save(data):
        raise OSError("simulated unavailable directory")

    monkeypatch.setattr(storage, "save", cannot_save)
    assert (
        client.post(base, files={"file": ("file.txt", b"no disk")}).status_code == 500
    )
    with connection() as db:
        assert db.execute("SELECT count(*) FROM documents").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM document_versions").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM document_chunks").fetchone() == (0,)
