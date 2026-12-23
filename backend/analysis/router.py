"""REST API запуска анализа и чтения сохранённых отчётов в пределах проекта."""

from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Path

from backend.analysis.llm import DeepSeekClient, DeepSeekConfig, JsonLLM
from backend.analysis.orchestrator import AnalysisOrchestrator
from backend.analysis.repository import repository
from backend.analysis.schemas import AnalysisReport, AnalysisRequest
from backend.rag.router import get_rag_service
from backend.rag.service import RagService

router = APIRouter(prefix="/projects/{project_id}/analyses", tags=["analysis"])
ProjectId = Annotated[
    UUID, Path(description="UUID проекта целевой и нормативных версий.")
]
AnalysisId = Annotated[UUID, Path(description="UUID сохранённого отчёта.")]


def get_llm() -> Iterator[JsonLLM]:
    """Создать клиент DeepSeek на время запроса и закрыть его по завершении."""
    config = DeepSeekConfig.from_env()
    with httpx.Client() as http:
        yield DeepSeekClient(http, config)


@router.post(
    "",
    status_code=201,
    summary="Запустить анализ документа",
    responses={
        404: {"description": "Целевая или нормативная версия не найдена в проекте."},
        409: {
            "description": "Нормативные версии не проиндексированы или цель без текста."
        },
        422: {"description": "Не прошла валидация или не найдены явные требования."},
        500: {"description": "Внутренняя ошибка анализа."},
        502: {"description": "Ошибка сети, доступа или формата ответа DeepSeek."},
        503: {"description": "Зависимость недоступна или достигнут лимит провайдера."},
        504: {"description": "Превышено время ожидания DeepSeek."},
    },
)
def create_analysis(
    project_id: ProjectId,
    request: AnalysisRequest,
    llm: Annotated[JsonLLM, Depends(get_llm)],
    rag: Annotated[RagService, Depends(get_rag_service)],
) -> AnalysisReport:
    """Синхронно проверить целевую версию из request в пределах project_id.

    Перед запросом нужно проиндексировать выбранные нормативные версии.
    HTTP 201 возвращает отчёт с частичным охватом и статусами требований.
    Ответ о сбое анализа содержит status, code, detail и, если удалось
    сохранить отчёт, analysis_id.
    """
    return AnalysisOrchestrator(rag, llm).run(project_id, request)


@router.get(
    "/{analysis_id}",
    summary="Получить отчёт об анализе",
    responses={
        404: {"description": "Отчёт не найден в проекте."},
        503: {"description": "PostgreSQL недоступен."},
    },
)
def get_analysis(project_id: ProjectId, analysis_id: AnalysisId) -> AnalysisReport:
    """Прочитать успешный или неудачный отчёт analysis_id внутри project_id.

    Чтение выполняется из PostgreSQL без обращения к DeepSeek.
    """
    with repository() as db:
        return db.get(project_id, analysis_id)
