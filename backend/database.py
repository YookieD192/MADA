"""Чтение настроек PostgreSQL, открытие подключений и проверка расширения pgvector."""

import os
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from dotenv import dotenv_values

_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class DatabaseConfigError(ValueError):
    """Настройки PostgreSQL неполны, некорректны или недоступны."""


@dataclass(frozen=True)
class DatabaseConfig:
    """Параметры подключения PostgreSQL. Пароль исключён из представления объекта."""

    dbname: str
    user: str
    password: str = field(repr=False)
    host: str
    port: int


def load_database_config() -> DatabaseConfig:
    """Загрузить параметры подключения из .env и окружения.

    Окружение имеет приоритет. Возвращает DatabaseConfig.
    При отсутствии или некорректности настроек возбуждается DatabaseConfigError.
    """
    try:
        local_env = dotenv_values(_ENV_FILE)
    except (OSError, UnicodeError):
        raise DatabaseConfigError("Cannot read the local .env file") from None

    def setting(name: str, default: str | None = None) -> str:
        value = os.environ.get(name, local_env.get(name, default))
        if value is None or not value.strip() or "\x00" in value:
            raise DatabaseConfigError(f"{name} must be set to a non-empty value")
        return value

    host = setting("POSTGRES_HOST", "127.0.0.1")
    if "," in host:
        raise DatabaseConfigError("POSTGRES_HOST must specify a single host")

    try:
        port = int(setting("POSTGRES_PORT", "5432"))
    except ValueError:
        raise DatabaseConfigError("POSTGRES_PORT must be an integer") from None
    if not 1 <= port <= 65535:
        raise DatabaseConfigError("POSTGRES_PORT must be between 1 and 65535")

    return DatabaseConfig(
        dbname=setting("POSTGRES_DB"),
        user=setting("POSTGRES_USER"),
        password=setting("POSTGRES_PASSWORD"),
        host=host,
        port=port,
    )


def connect(config: DatabaseConfig) -> psycopg.Connection:
    """Открыть psycopg.Connection с параметрами config и таймаутами.

    Вызывающая сторона закрывает соединение и управляет транзакцией.
    Ошибки подключения передаются как psycopg.Error.
    """
    return psycopg.connect(
        dbname=config.dbname,
        user=config.user,
        password=config.password,
        host=config.host,
        port=config.port,
        connect_timeout=3,
        options="-c statement_timeout=2000",
    )


def database_is_ready() -> bool:
    """Вернуть True, если PostgreSQL доступен и в текущей базе включён pgvector."""
    try:
        with (
            connect(load_database_config()) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_extension WHERE extname = %s"
                ")",
                ("vector",),
            )
            result = cursor.fetchone()
            return result == (True,)
    except (DatabaseConfigError, psycopg.Error):
        return False
