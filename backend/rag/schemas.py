from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class IndexResult(BaseModel):
    document_id: UUID
    version_id: UUID
    model_id: str
    indexed_chunks: int


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)
    ]
    version_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    min_similarity: Annotated[float, Field(ge=-1, le=1)] = -1


class SearchHit(BaseModel):
    document_id: UUID
    version_id: UUID
    chunk_id: UUID
    content: str
    source_locator: dict[str, Any]
    similarity: float


class SearchResult(BaseModel):
    model_id: str
    hits: list[SearchHit]
    unindexed_version_ids: list[UUID]
