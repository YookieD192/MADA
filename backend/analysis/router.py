from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends

from backend.analysis.llm import DeepSeekClient, DeepSeekConfig, JsonLLM
from backend.analysis.orchestrator import AnalysisOrchestrator
from backend.analysis.repository import repository
from backend.analysis.schemas import AnalysisReport, AnalysisRequest
from backend.rag.router import get_rag_service
from backend.rag.service import RagService

router = APIRouter(prefix="/projects/{project_id}/analyses", tags=["analysis"])


def get_llm() -> Iterator[JsonLLM]:
    config = DeepSeekConfig.from_env()
    with httpx.Client() as http:
        yield DeepSeekClient(http, config)


@router.post(
    "",
    status_code=201,
    responses={
        404: {"description": "Target or requirement version not found"},
        409: {
            "description": "Requirement versions must be indexed or target has no text"
        },
        422: {"description": "Invalid request or no normative evidence"},
        500: {"description": "Analysis failed"},
        502: {"description": "DeepSeek network, authentication or response error"},
        503: {"description": "Dependency unavailable or provider limit reached"},
        504: {"description": "DeepSeek timeout"},
    },
)
def create_analysis(
    project_id: UUID,
    request: AnalysisRequest,
    llm: Annotated[JsonLLM, Depends(get_llm)],
    rag: Annotated[RagService, Depends(get_rag_service)],
) -> AnalysisReport:
    return AnalysisOrchestrator(rag, llm).run(project_id, request)


@router.get(
    "/{analysis_id}", responses={404: {"description": "Analysis report not found"}}
)
def get_analysis(project_id: UUID, analysis_id: UUID) -> AnalysisReport:
    with repository() as db:
        return db.get(project_id, analysis_id)
