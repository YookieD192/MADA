"""Приложение FastAPI, маршруты состояния и преобразование доменных ошибок."""

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from backend.analysis.errors import AnalysisError
from backend.analysis.router import router as analysis_router
from backend.database import database_is_ready
from backend.documents.exceptions import DocumentError
from backend.documents.router import router as documents_router
from backend.rag.exceptions import RagError
from backend.rag.router import router as rag_router

app = FastAPI(
    title="MADA",
    description=(
        "Загрузка и версионирование документов, поиск по фрагментам в pgvector "
        "и анализ выбранной версии по нормативным документам проекта. "
        "Это локальный API. UUID проекта задаёт область операций."
    ),
    version="0.1.0",
)
app.include_router(documents_router)
app.include_router(rag_router)
app.include_router(analysis_router)


@app.exception_handler(DocumentError)
def document_error(request: Request, error: DocumentError) -> JSONResponse:
    """Вернуть HTTP-статус и сообщение ошибки документов."""
    return JSONResponse(status_code=error.status_code, content={"detail": str(error)})


@app.exception_handler(RagError)
def rag_error(request: Request, error: RagError) -> JSONResponse:
    """Вернуть HTTP-статус и сообщение ошибки индексации или поиска."""
    return JSONResponse(status_code=error.status_code, content={"detail": str(error)})


@app.exception_handler(AnalysisError)
def analysis_error(request: Request, error: AnalysisError) -> JSONResponse:
    """Вернуть безопасный код ошибки анализа и UUID отчёта, если он сохранён."""
    content = {"status": "failed", "code": error.code, "detail": str(error)}
    if error.analysis_id is not None:
        content["analysis_id"] = str(error.analysis_id)
    return JSONResponse(status_code=error.status_code, content=content)


@app.get("/health", summary="Проверить состояние API")
def health() -> dict[str, str]:
    """Вернуть состояние процесса FastAPI без обращения к PostgreSQL."""
    return {"status": "ok"}


@app.get(
    "/health/db",
    summary="Проверить PostgreSQL и pgvector",
    responses={503: {"description": "PostgreSQL недоступен или расширение отключено."}},
)
def health_db(response: Response) -> dict[str, str]:
    """Вернуть ok, если база данных доступна и расширение pgvector включено."""
    if database_is_ready():
        return {"status": "ok"}
    response.status_code = 503
    return {"status": "unavailable"}
