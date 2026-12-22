from unittest.mock import patch

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend import database
from backend.main import app

client = TestClient(app)


@pytest.fixture
def local_env(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_DB=mada_test\n"
        "POSTGRES_USER=mada_test\n"
        "POSTGRES_PASSWORD=test-password\n"
        "POSTGRES_HOST=127.0.0.1\n"
        "POSTGRES_PORT=55432\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(database, "_ENV_FILE", env_file)
    for name in (
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
    ):
        monkeypatch.delenv(name, raising=False)
    return env_file


def test_load_database_config(local_env, monkeypatch):
    monkeypatch.setenv("POSTGRES_PORT", "55433")

    config = database.load_database_config()

    assert config == database.DatabaseConfig(
        dbname="mada_test",
        user="mada_test",
        password="test-password",
        host="127.0.0.1",
        port=55433,
    )
    assert "test-password" not in repr(config)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("POSTGRES_DB", ""),
        ("POSTGRES_USER", ""),
        ("POSTGRES_PASSWORD", ""),
        ("POSTGRES_HOST", "host1,host2"),
        ("POSTGRES_PORT", "invalid"),
        ("POSTGRES_PORT", "0"),
        ("POSTGRES_PORT", "65536"),
    ],
)
def test_invalid_database_config(local_env, monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(database.DatabaseConfigError, match=name):
        database.load_database_config()


@pytest.mark.parametrize(
    ("has_vector", "status_code", "status"),
    [(True, 200, "ok"), (False, 503, "unavailable")],
)
def test_database_health_checks_for_vector(local_env, has_vector, status_code, status):
    with patch("backend.database.psycopg.connect") as connect:
        connection = connect.return_value.__enter__.return_value
        cursor_context = connection.cursor.return_value
        cursor = cursor_context.__enter__.return_value
        cursor.fetchone.return_value = (has_vector,)

        assert database.database_is_ready() is has_vector
        response = client.get("/health/db")

    assert response.status_code == status_code
    assert response.json() == {"status": status}
    assert connect.call_args.kwargs["connect_timeout"] == 3
    assert connect.call_args.kwargs["options"] == "-c statement_timeout=2000"
    assert "pg_catalog.pg_extension" in cursor.execute.call_args.args[0]
    assert cursor.execute.call_args.args[1] == ("vector",)
    cursor_context.__exit__.assert_called_with(None, None, None)
    connect.return_value.__exit__.assert_called_with(None, None, None)


def test_database_connection_error_does_not_expose_details(local_env):
    with patch(
        "backend.database.psycopg.connect",
        side_effect=psycopg.OperationalError("password=test-password"),
    ):
        assert database.database_is_ready() is False
        response = client.get("/health/db")
        health = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "test-password" not in response.text
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


def test_database_health_rejects_missing_config(local_env):
    local_env.unlink()
    with patch("backend.database.psycopg.connect") as connect:
        response = client.get("/health/db")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    connect.assert_not_called()
