from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from backend.rag.embeddings import EmbeddingProvider
from backend.rag.exceptions import EmbeddingUnavailable
from backend.rag.schemas import IndexResult, SearchRequest, SearchResult
from backend.rag.service import RagService

router = APIRouter(
    prefix="/projects/{project_id}/rag",
    tags=["rag"],
    responses={
        404: {"description": "Version not found in the project"},
        503: {"description": "Embedding model or retrieval database unavailable"},
    },
)


def get_embedding_provider() -> EmbeddingProvider:
    try:
        from backend.rag.e5 import e5_provider
    except (ImportError, OSError):
        raise EmbeddingUnavailable() from None

    return e5_provider


def get_rag_service(
    provider: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
) -> RagService:
    return RagService(provider)


Service = Annotated[RagService, Depends(get_rag_service)]


@router.post(
    "/versions/{version_id}/index",
    responses={409: {"description": "Source chunks are incomplete"}},
)
def index_version(project_id: UUID, version_id: UUID, service: Service) -> IndexResult:
    return service.index_version(project_id, version_id)


@router.post("/search")
def search(project_id: UUID, request: SearchRequest, service: Service) -> SearchResult:
    return service.search(project_id, request)
