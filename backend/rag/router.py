"""REST API индексации и семантического поиска по версиям в пределах проекта."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path

from backend.rag.embeddings import EmbeddingProvider
from backend.rag.exceptions import EmbeddingUnavailable
from backend.rag.schemas import IndexResult, SearchRequest, SearchResult
from backend.rag.service import RagService

router = APIRouter(
    prefix="/projects/{project_id}/rag",
    tags=["rag"],
    responses={
        404: {"description": "Версия отсутствует в проекте."},
        503: {"description": "Модель эмбеддингов или PostgreSQL недоступны."},
    },
)


def get_embedding_provider() -> EmbeddingProvider:
    """Получить общий ленивый провайдер E5 или возбудить EmbeddingUnavailable."""
    try:
        from backend.rag.e5 import e5_provider
    except (ImportError, OSError):
        raise EmbeddingUnavailable() from None

    return e5_provider


def get_rag_service(
    provider: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
) -> RagService:
    """Связать сервис индексации и поиска с внедрённым провайдером."""
    return RagService(provider)


Service = Annotated[RagService, Depends(get_rag_service)]
ProjectId = Annotated[UUID, Path(description="UUID проекта для индексации и поиска.")]
VersionId = Annotated[UUID, Path(description="UUID версии для индексации.")]


@router.post(
    "/versions/{version_id}/index",
    summary="Проиндексировать версию",
    responses={409: {"description": "В версии отсутствуют исходные фрагменты."}},
)
def index_version(
    project_id: ProjectId, version_id: VersionId, service: Service
) -> IndexResult:
    """Проиндексировать version_id внутри project_id и вернуть размер индекса.

    Повторная индексация версии обновляет векторы текущей модели.
    """
    return service.index_version(project_id, version_id)


@router.post("/search", summary="Найти релевантные фрагменты")
def search(
    project_id: ProjectId, request: SearchRequest, service: Service
) -> SearchResult:
    """Вернуть фрагменты по запросу и версиям из request внутри project_id.

    Версии с неполным индексом исключаются из выдачи и возвращаются
    в unindexed_version_ids. HTTP 422 также возможен для запроса,
    превышающего контекст модели.
    """
    return service.search(project_id, request)
