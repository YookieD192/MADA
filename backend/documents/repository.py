"""Запросы PostgreSQL для проектов, документов, версий и фрагментов."""

from dataclasses import dataclass
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.documents.chunking import Chunk
from backend.documents.exceptions import DocumentError
from backend.documents.schemas import DocumentMetadata, VersionMetadata

_METADATA_FIELDS = """
    id, document_id, version_number, original_filename, format, size_bytes,
    sha256, chunk_count, created_at
"""

_DOCUMENT_QUERY = f"""
    SELECT d.id, d.project_id, d.created_at, to_jsonb(v) AS latest_version
    FROM documents AS d
    JOIN LATERAL (
        SELECT {_METADATA_FIELDS} FROM document_versions
        WHERE document_id = d.id ORDER BY version_number DESC LIMIT 1
    ) AS v ON true
    WHERE d.project_id = %s
"""


@dataclass(frozen=True)
class PreparedDocument:
    """Проверенные метаданные, полный текст и фрагменты перед записью версии."""

    filename: str
    format: str
    size_bytes: int
    sha256: str
    text: str
    chunks: list[Chunk]


class DocumentRepository:
    """Запросы документов в транзакции переданного подключения PostgreSQL."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def require_project(self, project_id: UUID) -> None:
        """Проверить существование project_id или сообщить DocumentError 404."""
        if (
            self.connection.execute(
                "SELECT 1 FROM projects WHERE id = %s", (project_id,)
            ).fetchone()
            is None
        ):
            raise DocumentError(404, "Project not found")

    def require_document(
        self, project_id: UUID, document_id: UUID, *, lock: bool = False
    ) -> None:
        """Проверить принадлежность document_id проекту project_id.

        При lock=True блокирует строку до завершения транзакции. Отсутствие
        документа в проекте приводит к DocumentError со статусом 404.
        """
        query = "SELECT 1 FROM documents WHERE project_id = %s AND id = %s"
        if lock:
            query += " FOR UPDATE"
        if self.connection.execute(query, (project_id, document_id)).fetchone() is None:
            raise DocumentError(404, "Document not found in this project")

    def create_document(self, project_id: UUID, sha256: str) -> tuple[UUID, bool]:
        """Создать документ или получить существующий по project_id и начальному sha256.

        Возвращает UUID и признак создания. Если конфликтующая запись исчезла,
        возбуждается DocumentError со статусом 409.
        """
        row = self.connection.execute(
            "INSERT INTO documents (project_id, initial_sha256) VALUES (%s, %s) "
            "ON CONFLICT (project_id, initial_sha256) DO NOTHING RETURNING id",
            (project_id, sha256),
        ).fetchone()
        if row is not None:
            return row[0], True
        existing = self.connection.execute(
            "SELECT id FROM documents WHERE project_id = %s AND initial_sha256 = %s",
            (project_id, sha256),
        ).fetchone()
        if existing is None:
            raise DocumentError(409, "Document changed concurrently, retry the upload")
        return existing[0], False

    def version_by_hash(self, document_id: UUID, sha256: str) -> VersionMetadata | None:
        """Найти версию document_id с данным sha256 либо вернуть None."""
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                f"SELECT {_METADATA_FIELDS} FROM document_versions "
                "WHERE document_id = %s AND sha256 = %s",
                (document_id, sha256),
            )
            row = cursor.fetchone()
        return VersionMetadata.model_validate(row) if row is not None else None

    def insert_version(
        self, document_id: UUID, item: PreparedDocument, storage_key: str
    ) -> VersionMetadata:
        """Записать следующую версию document_id и её фрагменты из item.

        Связывает версию с оригиналом storage_key и возвращает её метаданные.
        Вызывающая сторона обеспечивает сериализацию записи версий.
        """
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                INSERT INTO document_versions (
                    document_id, version_number, original_filename, format,
                    size_bytes, sha256, storage_key, extracted_text, chunk_count
                )
                SELECT %s, COALESCE(max(version_number), 0) + 1, %s, %s, %s, %s,
                       %s, %s, %s
                FROM document_versions WHERE document_id = %s
                """
                f" RETURNING {_METADATA_FIELDS}",
                (
                    document_id,
                    item.filename,
                    item.format,
                    item.size_bytes,
                    item.sha256,
                    storage_key,
                    item.text,
                    len(item.chunks),
                    document_id,
                ),
            )
            version = VersionMetadata.model_validate(cursor.fetchone())
            cursor.executemany(
                "INSERT INTO document_chunks (version_id, chunk_number, content, "
                "source_locator) VALUES (%s, %s, %s, %s)",
                (
                    (version.id, number, chunk.content, Jsonb(chunk.locator))
                    for number, chunk in enumerate(item.chunks, start=1)
                ),
            )
        return version

    def list_documents(self, project_id: UUID) -> list[DocumentMetadata]:
        """Вернуть документы project_id с последними версиями в порядке создания.

        Неизвестный project_id приводит к DocumentError со статусом 404.
        """
        self.require_project(project_id)
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                _DOCUMENT_QUERY + " ORDER BY d.created_at, d.id", (project_id,)
            )
            return [DocumentMetadata.model_validate(row) for row in cursor]

    def get_document(self, project_id: UUID, document_id: UUID) -> DocumentMetadata:
        """Вернуть документ document_id с последней версией внутри project_id.

        DocumentError со статусом 404 означает отсутствие документа в проекте.
        """
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                _DOCUMENT_QUERY + " AND d.id = %s", (project_id, document_id)
            )
            row = cursor.fetchone()
        if row is None:
            raise DocumentError(404, "Document not found in this project")
        return DocumentMetadata.model_validate(row)

    def list_versions(
        self, project_id: UUID, document_id: UUID
    ) -> list[VersionMetadata]:
        """Вернуть версии document_id по возрастанию номера внутри project_id.

        DocumentError со статусом 404 означает отсутствие документа в проекте.
        """
        self.require_document(project_id, document_id)
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                f"SELECT {_METADATA_FIELDS} FROM document_versions "
                "WHERE document_id = %s ORDER BY version_number",
                (document_id,),
            )
            return [VersionMetadata.model_validate(row) for row in cursor]
