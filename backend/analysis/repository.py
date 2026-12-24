"""Чтение целевых выдержек и сохранение JSONB-отчётов анализа в PostgreSQL."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.analysis.errors import AnalysisError
from backend.analysis.schemas import AnalysisReport, SourceExcerpt
from backend.database import DatabaseConfigError, connect, load_database_config

TARGET_CHUNK_LIMIT = 12
EXCERPT_LIMIT = 2000


class AnalysisRepository:
    """Запросы анализа в транзакции переданного подключения PostgreSQL."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def target(
        self, project_id: UUID, version_id: UUID
    ) -> tuple[UUID, int, list[SourceExcerpt], bool]:
        """Получить целевую version_id внутри project_id и первые фрагменты по порядку.

        Возвращает UUID документа, общее число фрагментов, выборку и признак
        ограничения контекста. Отсутствие версии приводит к AnalysisError 404.
        """
        version = self.connection.execute(
            """SELECT d.id, v.chunk_count FROM document_versions AS v
               JOIN documents AS d ON d.id = v.document_id
               WHERE v.id = %s AND d.project_id = %s""",
            (version_id, project_id),
        ).fetchone()
        if version is None:
            raise AnalysisError(404, "target_not_found", "Target version not found")
        document_id, total = version
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id AS chunk_id, version_id, source_locator,
                          left(content, %s) AS content,
                          char_length(content) > %s AS clipped
                   FROM document_chunks WHERE version_id = %s
                   ORDER BY chunk_number LIMIT %s""",
                (EXCERPT_LIMIT, EXCERPT_LIMIT, version_id, TARGET_CHUNK_LIMIT),
            )
            rows = cursor.fetchall()
        clipped = False
        for row in rows:
            clipped |= row.pop("clipped")
        excerpts = [SourceExcerpt(document_id=document_id, **row) for row in rows]
        return document_id, total, excerpts, clipped or len(excerpts) != total

    def save(self, report: AnalysisReport) -> None:
        """Сохранить report в JSONB только для целевой версии из указанного проекта.

        Отсутствие целевой версии приводит к AnalysisError 404.
        """
        row = self.connection.execute(
            """INSERT INTO analysis_reports (id, version_id, report)
               SELECT %s, v.id, %s FROM document_versions AS v
               JOIN documents AS d ON d.id = v.document_id
               WHERE v.id = %s AND d.project_id = %s RETURNING id""",
            (
                report.id,
                Jsonb(report.model_dump(mode="json")),
                report.version_id,
                report.project_id,
            ),
        ).fetchone()
        if row is None:
            raise AnalysisError(404, "target_not_found", "Target version not found")

    def get(self, project_id: UUID, analysis_id: UUID) -> AnalysisReport:
        """Вернуть отчёт analysis_id из project_id с поддержкой старых форматов.

        Отчёт, отсутствующий в проекте, приводит к AnalysisError 404.
        """
        row = self.connection.execute(
            """SELECT a.report FROM analysis_reports AS a
               JOIN document_versions AS v ON v.id = a.version_id
               JOIN documents AS d ON d.id = v.document_id
               WHERE d.project_id = %s AND a.id = %s""",
            (project_id, analysis_id),
        ).fetchone()
        if row is None:
            raise AnalysisError(404, "analysis_not_found", "Analysis report not found")
        return AnalysisReport.model_validate(row[0])


@contextmanager
def repository() -> Iterator[AnalysisRepository]:
    """Открыть транзакцию репозитория анализа.

    Ошибки настроек и PostgreSQL преобразуются в AnalysisError 503.
    """
    try:
        with connect(load_database_config()) as connection:
            yield AnalysisRepository(connection)
    except (DatabaseConfigError, psycopg.Error):
        raise AnalysisError(
            503, "analysis_db_unavailable", "Analysis database unavailable"
        ) from None
