"""Допустимые коды ошибок анализа и тип ошибки для преобразования в HTTP."""

from typing import Literal, get_args
from uuid import UUID

AnalysisErrorCode = Literal[
    "analysis_db_unavailable",
    "analysis_internal_error",
    "analysis_not_found",
    "invalid_llm_config",
    "invalid_llm_output",
    "llm_auth_failed",
    "llm_network_error",
    "llm_quota_exceeded",
    "llm_rate_limited",
    "llm_timeout",
    "llm_upstream_error",
    "missing_api_key",
    "no_requirement_sources",
    "no_requirements",
    "rag_unavailable",
    "requirements_not_found",
    "requirements_not_indexed",
    "target_has_no_chunks",
    "target_not_found",
]


class AnalysisError(Exception):
    """Ошибка анализа с HTTP-статусом, безопасным кодом и необязательным UUID отчёта."""

    def __init__(self, status_code: int, code: AnalysisErrorCode, message: str) -> None:
        if code not in get_args(AnalysisErrorCode):
            status_code, code, message = (
                500,
                "analysis_internal_error",
                "Analysis failed",
            )
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.analysis_id: UUID | None = None
