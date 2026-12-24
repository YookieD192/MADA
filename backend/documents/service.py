"""Подготовка оригиналов, разбиение текста и транзакционное версионирование."""

import hashlib
import logging
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePath
from uuid import UUID

import psycopg

from backend.database import DatabaseConfigError, connect, load_database_config
from backend.documents.chunking import chunk_text
from backend.documents.config import DocumentSettings
from backend.documents.exceptions import DocumentError
from backend.documents.extractors import extract
from backend.documents.repository import DocumentRepository, PreparedDocument
from backend.documents.schemas import DocumentMetadata, VersionMetadata
from backend.documents.storage import DocumentStorage

_LOG = logging.getLogger(__name__)
_FORMATS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
}


class DocumentService:
    """Сервис документов с конфигурацией settings и хранилищем storage."""

    def __init__(self, settings: DocumentSettings, storage: DocumentStorage) -> None:
        self.settings = settings
        self.storage = storage

    @contextmanager
    def repository(self) -> Iterator[DocumentRepository]:
        """Открыть транзакцию и преобразовать ошибки PostgreSQL в DocumentError."""
        try:
            with connect(load_database_config()) as connection:
                yield DocumentRepository(connection)
        except (DatabaseConfigError, psycopg.Error):
            raise DocumentError(503, "Document database is unavailable") from None

    @staticmethod
    def _validate_filename(filename: str) -> str:
        """Проверить имя файла и вернуть формат по расширению."""
        if not 1 <= len(filename) <= 255:
            raise DocumentError(422, "Invalid original filename")
        if filename != filename.strip():
            raise DocumentError(422, "Invalid original filename")
        if filename in {".", ".."}:
            raise DocumentError(422, "Invalid original filename")
        for char in filename:
            if char in "/\\:":
                raise DocumentError(422, "Invalid original filename")
            if unicodedata.category(char).startswith("C"):
                raise DocumentError(422, "Invalid original filename")

        format = _FORMATS.get(PurePath(filename).suffix.lower())
        if format is None:
            raise DocumentError(
                415, "Supported formats are PDF, DOCX, TXT and Markdown"
            )
        return format

    def _validate_file_data(self, data: bytes) -> None:
        if not data:
            raise DocumentError(422, "File is empty")
        if len(data) > self.settings.max_file_bytes:
            raise DocumentError(413, "File exceeds the upload limit")

    def _prepare(self, filename: str, data: bytes) -> PreparedDocument:
        """Проверить имя и байты файла, затем подготовить текст и фрагменты версии."""
        format = self._validate_filename(filename)
        self._validate_file_data(data)

        digest = hashlib.sha256(data).hexdigest()
        segments = extract(data, format)
        text, chunks = chunk_text(segments, self.settings)
        return PreparedDocument(filename, format, len(data), digest, text, chunks)

    def _persist(
        self,
        repository: DocumentRepository,
        document_id: UUID,
        item: PreparedDocument,
        data: bytes,
    ) -> VersionMetadata:
        """Сохранить оригинал и попытаться удалить его при ошибке вставки версии."""
        try:
            key = self.storage.save(data)
        except OSError:
            raise DocumentError(500, "Original could not be saved") from None
        try:
            return repository.insert_version(document_id, item, key)
        except Exception:
            try:
                self.storage.delete(key)
            except OSError:
                _LOG.warning("Could not remove an uncommitted document original")
            raise

    def upload(
        self,
        project_id: UUID,
        filename: str,
        data: bytes,
        document_id: UUID | None = None,
    ) -> tuple[VersionMetadata, bool]:
        """Загрузить байты data с именем filename в проект project_id.

        Если document_id указан, версия добавляется к существующему документу.
        Возвращает метаданные и признак создания. При повторе исходных байтов
        возвращаются метаданные существующей версии и False.
        DocumentError описывает ошибки валидации, доступа к проекту,
        разбора, сохранения оригинала или работы PostgreSQL.
        """
        item = self._prepare(filename, data)
        with self.repository() as repository:
            if document_id is None:
                repository.require_project(project_id)
                document_id, _ = repository.create_document(project_id, item.sha256)
            else:
                repository.require_document(project_id, document_id, lock=True)
            existing = repository.version_by_hash(document_id, item.sha256)
            if existing is not None:
                return existing, False
            version = self._persist(repository, document_id, item, data)
        return version, True

    def list_documents(self, project_id: UUID) -> list[DocumentMetadata]:
        """Вернуть метаданные документов project_id с последней версией каждого."""
        with self.repository() as repository:
            return repository.list_documents(project_id)

    def get_document(self, project_id: UUID, document_id: UUID) -> DocumentMetadata:
        """Получить метаданные document_id в project_id или сообщить DocumentError."""
        with self.repository() as repository:
            return repository.get_document(project_id, document_id)

    def list_versions(
        self, project_id: UUID, document_id: UUID
    ) -> list[VersionMetadata]:
        """Вернуть версии document_id внутри project_id в порядке номера версии."""
        with self.repository() as repository:
            return repository.list_versions(project_id, document_id)
