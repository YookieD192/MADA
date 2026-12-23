from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from backend.analysis import repository as analysis_repository
from backend.database import connect, load_database_config
from backend.documents import router, service
from backend.documents.config import DocumentSettings
from backend.documents.storage import FileDocumentStorage
from backend.main import app
from backend.migrations import migrate
from backend.rag import service as rag_service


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
    monkeypatch.setattr(rag_service, "connect", connect_test)
    monkeypatch.setattr(analysis_repository, "connect", connect_test)
    app.dependency_overrides[router._service] = lambda: documents
    try:
        with connect_test(db_config) as db:
            assert migrate(db) == [
                "001_enable_pgvector",
                "002_documents",
                "003_chunk_embeddings",
                "004_analysis_reports",
            ]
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
