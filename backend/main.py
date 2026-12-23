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
    description="Multi-Agent Document Analyzer",
    version="0.1.0",
)
app.include_router(documents_router)
app.include_router(rag_router)
app.include_router(analysis_router)


@app.exception_handler(DocumentError)
def document_error(request: Request, error: DocumentError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content={"detail": str(error)})


@app.exception_handler(RagError)
def rag_error(request: Request, error: RagError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content={"detail": str(error)})


@app.exception_handler(AnalysisError)
def analysis_error(request: Request, error: AnalysisError) -> JSONResponse:
    content = {"status": "failed", "code": error.code, "detail": str(error)}
    if error.analysis_id is not None:
        content["analysis_id"] = str(error.analysis_id)
    return JSONResponse(status_code=error.status_code, content=content)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/db", responses={503: {"description": "Database unavailable"}})
def health_db(response: Response) -> dict[str, str]:
    if database_is_ready():
        return {"status": "ok"}
    response.status_code = 503
    return {"status": "unavailable"}
