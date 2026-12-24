"""Модели метаданных документов и их версий для REST API."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class VersionMetadata(BaseModel):
    """Неизменяемые метаданные файла и извлечённых фрагментов.

    id идентифицирует версию, document_id объединяет версии одного документа.
    Номер версии начинается с единицы, размер указан в байтах.
    """

    id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    format: Literal["pdf", "docx", "txt", "md"]
    size_bytes: int
    sha256: str
    chunk_count: int
    created_at: datetime


class DocumentMetadata(BaseModel):
    """Документ выбранного проекта с метаданными его последней версии."""

    id: UUID
    project_id: UUID
    created_at: datetime
    latest_version: VersionMetadata
