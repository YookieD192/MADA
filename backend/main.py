from fastapi import FastAPI, Response

from backend.database import database_is_ready

app = FastAPI(
    title="MADA",
    description="Multi-Agent Document Analyzer",
    version="0.1.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/db", responses={503: {"description": "Database unavailable"}})
def health_db(response: Response) -> dict[str, str]:
    if database_is_ready():
        return {"status": "ok"}
    response.status_code = 503
    return {"status": "unavailable"}
