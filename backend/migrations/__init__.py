from pathlib import Path

from psycopg import Connection

_SQL_DIRECTORY = Path(__file__).with_name("sql")


def migrate(connection: Connection) -> list[str]:
    applied: list[str] = []
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(716205037)")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """)
        versions = {
            row[0]
            for row in connection.execute("SELECT version FROM schema_migrations")
        }
        for path in sorted(_SQL_DIRECTORY.glob("*.sql")):
            if path.stem not in versions:
                connection.execute(path.read_text(encoding="utf-8"))
                connection.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,)
                )
                applied.append(path.stem)
    return applied
