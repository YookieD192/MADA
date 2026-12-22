from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class VersionMetadata(BaseModel):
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
    id: UUID
    project_id: UUID
    created_at: datetime
    latest_version: VersionMetadata
