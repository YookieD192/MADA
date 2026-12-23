"""Командная строка для миграций PostgreSQL и создания проекта."""

import argparse

import psycopg

from backend.database import DatabaseConfigError, connect, load_database_config
from backend.migrations import migrate


def main() -> None:
    """Разобрать аргументы, применить миграции и при необходимости создать проект.

    UUID созданного проекта выводится в stdout. Некорректная команда или
    ошибка подключения завершают запуск через SystemExit.
    """
    parser = argparse.ArgumentParser(description="Apply MADA database migrations")
    parser.add_argument("--create-project", metavar="NAME")
    args = parser.parse_args()
    project_name = args.create_project
    if project_name is not None and not 1 <= len(project_name.strip()) <= 200:
        parser.error("project name must contain 1 to 200 characters")

    try:
        with connect(load_database_config()) as connection:
            applied = migrate(connection)
            if project_name is not None:
                project = connection.execute(
                    "INSERT INTO projects (name) VALUES (%s) RETURNING id",
                    (project_name.strip(),),
                ).fetchone()
    except (DatabaseConfigError, psycopg.Error) as error:
        raise SystemExit(
            f"Database operation failed ({type(error).__name__})."
        ) from None

    print("Applied: " + (", ".join(applied) or "no pending migrations"))
    if project_name is not None and project is not None:
        print(f"Project ID: {project[0]}")


if __name__ == "__main__":
    main()
