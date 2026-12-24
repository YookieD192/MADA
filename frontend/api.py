"""Синхронный HTTP-клиент Streamlit для REST API FastAPI."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

_ERROR_CODES = {
    "analysis_db_unavailable": "База данных анализа недоступна.",
    "analysis_internal_error": "Сервер не смог завершить анализ.",
    "invalid_llm_config": "Проверьте настройки DeepSeek на сервере.",
    "invalid_llm_output": "Ответ DeepSeek не прошёл проверку.",
    "llm_auth_failed": "DeepSeek отклонил учётные данные сервера.",
    "llm_network_error": "Backend не может связаться с DeepSeek.",
    "llm_quota_exceeded": "Недостаточно средств на балансе DeepSeek.",
    "llm_rate_limited": "Достигнут лимит запросов DeepSeek.",
    "llm_timeout": "DeepSeek не ответил вовремя.",
    "llm_upstream_error": "DeepSeek вернул ошибку.",
    "missing_api_key": "Задайте DEEPSEEK_API_KEY в окружении backend.",
    "no_requirement_sources": "В выбранных версиях не найдены нормативные выдержки.",
    "no_requirements": "В выдержках не найдены явные требования.",
    "rag_unavailable": "Поиск нормативных требований недоступен.",
    "requirements_not_found": "Одна из нормативных версий не найдена в проекте.",
    "requirements_not_indexed": "Нормативные версии нужно проиндексировать.",
    "target_has_no_chunks": "В целевой версии нет извлечённого текста.",
    "target_not_found": "Целевая версия не найдена в проекте.",
}
_HTTP_ERRORS = {
    400: "Backend не смог обработать запрос.",
    404: "Объект не найден в выбранном проекте. Проверьте UUID.",
    408: "Истекло время загрузки файла.",
    409: "Текущее состояние документа не позволяет выполнить операцию.",
    413: "Размер файла превышает ограничение backend.",
    415: "Backend не поддерживает этот формат файла.",
    422: "Backend отклонил данные. Проверьте выбор версий или содержимое файла.",
    503: "Одна из служб backend недоступна. Проверьте PostgreSQL и настройки.",
}


def error_message(code: str | None, status: int = 0) -> str:
    """Подобрать сообщение интерфейса по безопасному code или HTTP status."""
    return _ERROR_CODES.get(code, _HTTP_ERRORS.get(status, "Backend вернул ошибку."))


class BackendError(Exception):
    """Ошибка обращения к REST API с необязательным UUID отчёта об анализе."""

    def __init__(self, message: str, analysis_id: str | None = None) -> None:
        super().__init__(message)
        self.analysis_id = analysis_id


class BackendClient:
    """Клиент MADA поверх переданного httpx.Client."""

    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def _request[Payload: (dict, list)](
        self,
        method: str,
        path: str,
        expected: type[Payload],
        *,
        read_timeout: int = 45,
        **kwargs,
    ) -> Payload:
        """Отправить HTTP-запрос и проверить тип JSON-ответа.

        Таймаут, ошибка сети, ошибочный HTTP-статус или неожиданный тип JSON
        приводят к BackendError. Если API вернул UUID отчёта об ошибке, он сохраняется.
        """
        try:
            response = self.http.request(
                method, path, timeout=httpx.Timeout(read_timeout, connect=5), **kwargs
            )
        except httpx.TimeoutException:
            raise BackendError(
                "Backend не ответил вовремя. Запрос мог продолжить выполнение."
            ) from None
        except httpx.HTTPError:
            raise BackendError(
                "Нет связи с backend. Проверьте запуск приложения."
            ) from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            error = data if isinstance(data, dict) else {}
            code = error.get("code")
            analysis_id = error.get("analysis_id")
            raise BackendError(
                error_message(
                    code if isinstance(code, str) else None, response.status_code
                ),
                analysis_id if isinstance(analysis_id, str) else None,
            )
        if not isinstance(data, expected):
            raise BackendError("Backend вернул ответ в неожиданном формате.")
        return data

    def list_documents(self, project_id: str) -> list[dict]:
        """Получить документы project_id с последними версиями."""
        return self._request("GET", f"/projects/{project_id}/documents", list)

    def upload(self, project_id: str, filename: str, content: bytes) -> dict:
        """Отправить content под именем filename в project_id.

        Возвращает метаданные новой или существующей идентичной версии.
        При ошибке загрузки возбуждается BackendError.
        """
        return self._request(
            "POST",
            f"/projects/{project_id}/documents",
            dict,
            files={"file": (filename, content)},
            read_timeout=180,
        )

    def index(self, project_id: str, version_id: str) -> None:
        """Вызвать индексацию version_id внутри project_id.

        Ответ используется для подтверждения результата. Ошибка передаётся
        как BackendError.
        """
        self._request(
            "POST",
            f"/projects/{project_id}/rag/versions/{version_id}/index",
            dict,
            read_timeout=900,
        )

    def analyze(
        self, project_id: str, target_id: str, requirement_ids: list[str]
    ) -> dict:
        """Запросить анализ target_id в project_id по версиям requirement_ids.

        Возвращает сохранённый результат анализа. При сбое передаёт BackendError.
        Если отчёт о сбое сохранён, исключение содержит его UUID.
        """
        return self._request(
            "POST",
            f"/projects/{project_id}/analyses",
            dict,
            json={"version_id": target_id, "requirement_version_ids": requirement_ids},
            read_timeout=900,
        )

    def get_report(self, project_id: str, report_id: str) -> dict:
        """Получить сохранённый report_id из project_id.

        Недоступный отчёт или ошибка запроса приводят к BackendError.
        """
        return self._request(
            "GET", f"/projects/{project_id}/analyses/{report_id}", dict
        )


@contextmanager
def backend_client() -> Iterator[BackendClient]:
    """Открыть клиент для MADA_BACKEND_URL и закрыть его при выходе из контекста."""
    url = os.environ.get("MADA_BACKEND_URL", "http://127.0.0.1:8000")
    with httpx.Client(base_url=url, trust_env=False) as http:
        yield BackendClient(http)
