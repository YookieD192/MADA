import os

import psycopg
import pytest

from backend.database import DatabaseConfigError, connect, load_database_config

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MADA_RUN_DB_TESTS") != "1",
        reason="Set MADA_RUN_DB_TESTS=1 to test a real PostgreSQL database",
    ),
]


@pytest.fixture
def connection():
    try:
        db = connect(load_database_config())
    except (DatabaseConfigError, psycopg.Error):
        pytest.fail(
            "Cannot connect to PostgreSQL. Check the .env settings and Docker Compose.",
            pytrace=False,
        )
    with db:
        yield db


def test_database_connection_and_pgvector(connection):
    with connection.cursor() as cursor:
        assert cursor.execute("SELECT 1").fetchone() == (1,)
        extension = cursor.execute(
            "SELECT extversion FROM pg_catalog.pg_extension WHERE extname = %s",
            ("vector",),
        ).fetchone()
        assert extension is not None, "The vector extension must be enabled"


def test_nearest_vector(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE test_vectors (id integer, embedding vector(3)) "
            "ON COMMIT DROP"
        )
        cursor.executemany(
            "INSERT INTO test_vectors (id, embedding) VALUES (%s, %s::vector)",
            [(1, "[1,0,0]"), (2, "[0,1,0]"), (3, "[0,0,1]")],
        )
        nearest = cursor.execute(
            "SELECT id FROM test_vectors ORDER BY embedding <-> %s::vector LIMIT 1",
            ("[0.9,0.1,0]",),
        ).fetchone()
        assert nearest == (1,)
