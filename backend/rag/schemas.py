"""Модели HTTP-запросов и ответов для индексации и семантического поиска."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class IndexResult(BaseModel):
    """Идентификаторы документа, версии, модели и число записанных векторов."""

    document_id: UUID
    version_id: UUID
    model_id: str
    indexed_chunks: int


class SearchRequest(BaseModel):
    """Текст запроса и явная область поиска.

    version_ids ограничивает поиск выбранными версиями проекта, limit —
    число совпадений, min_similarity — нижнюю границу косинусной близости.
    """

    model_config = ConfigDict(extra="forbid")

    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=8192),
        Field(description="Текст запроса для кодирования моделью E5."),
    ]
    version_ids: Annotated[
        list[UUID],
        Field(min_length=1, max_length=100, description="UUID версий одного проекта."),
    ]
    limit: Annotated[int, Field(ge=1, le=50, description="Максимум совпадений.")] = 10
    min_similarity: Annotated[
        float, Field(ge=-1, le=1, description="Нижний порог косинусной близости.")
    ] = -1


class SearchHit(BaseModel):
    """Текст найденного фрагмента, UUID, исходный локатор и косинусная близость."""

    document_id: UUID
    version_id: UUID
    chunk_id: UUID
    content: str
    source_locator: dict[str, Any]
    similarity: float


class SearchResult(BaseModel):
    """Результаты поиска и версии, исключённые из выдачи из-за неполного индекса."""

    model_id: str
    hits: list[SearchHit]
    unindexed_version_ids: list[UUID]
