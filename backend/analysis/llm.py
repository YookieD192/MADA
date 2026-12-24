"""JSON-клиент DeepSeek, конфигурация провайдера и учёт токенов на запрос анализа."""

import os
from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import BaseModel, NonNegativeInt, SecretStr, ValidationError

from backend.analysis.errors import AnalysisError
from backend.analysis.schemas import TokenUsage

_ENDPOINT = "https://api.deepseek.com/chat/completions"


def invalid_output() -> AnalysisError:
    """Создать безопасную ошибку провайдера для невалидного результата."""
    return AnalysisError(
        502, "invalid_llm_output", "DeepSeek returned an invalid answer"
    )


@dataclass(frozen=True)
class DeepSeekConfig:
    """Ключ, модель, сетевой таймаут и максимальное число токенов ответа DeepSeek."""

    api_key: SecretStr
    model: str = "deepseek-flash"
    timeout: float = 60
    max_tokens: int = 4096

    @classmethod
    def from_env(cls) -> "DeepSeekConfig":
        """Прочитать и проверить параметры DeepSeek из окружения процесса.

        Возвращает конфигурацию с защищённым представлением ключа.
        Отсутствующий ключ или некорректные параметры приводят к AnalysisError.
        """
        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise AnalysisError(503, "missing_api_key", "DEEPSEEK_API_KEY is not set")
        model = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash").strip()
        try:
            timeout = float(os.environ.get("DEEPSEEK_TIMEOUT", "60"))
            max_tokens = int(os.environ.get("DEEPSEEK_MAX_TOKENS", "4096"))
        except ValueError:
            raise cls._invalid_config() from None
        if (
            not model
            or not 1 <= timeout <= 120
            or not 1 <= max_tokens <= 16384
            or not key.isascii()
            or not all(32 < ord(char) < 127 for char in key)
        ):
            raise cls._invalid_config()
        return cls(SecretStr(key), model, timeout, max_tokens)

    @staticmethod
    def _invalid_config() -> AnalysisError:
        return AnalysisError(503, "invalid_llm_config", "DeepSeek settings are invalid")


class JsonLLM(Protocol):
    """Контракт структурированных ответов модели и статистики вызовов для агентов."""

    @property
    def token_usage(self) -> TokenUsage: ...

    def complete[Output: BaseModel](
        self, system: str, data: BaseModel, output: type[Output]
    ) -> Output: ...


class DeepSeekUsage(BaseModel):
    """Проверяемые счётчики входных, выходных и суммарных токенов одного ответа."""

    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    total_tokens: NonNegativeInt


class DeepSeekClient:
    """Клиент DeepSeek для одного запуска анализа на базе http и config."""

    def __init__(self, http: httpx.Client, config: DeepSeekConfig) -> None:
        self.http = http
        self.config = config
        self._calls = 0
        self._usage: list[DeepSeekUsage] = []

    @property
    def token_usage(self) -> TokenUsage:
        """Вернуть счётчики вызовов и суммы по ответам с корректным usage.

        Если провайдер не прислал ни одного корректного набора счётчиков,
        суммы токенов отсутствуют.
        """
        return TokenUsage(
            calls=self._calls,
            calls_with_usage=len(self._usage),
            input_tokens=sum(item.prompt_tokens for item in self._usage)
            if self._usage
            else None,
            output_tokens=sum(item.completion_tokens for item in self._usage)
            if self._usage
            else None,
            total_tokens=sum(item.total_tokens for item in self._usage)
            if self._usage
            else None,
        )

    def complete[Output: BaseModel](
        self, system: str, data: BaseModel, output: type[Output]
    ) -> Output:
        """Отправить системную инструкцию system и структурированный запрос data.

        Возвращает JSON-ответ, проверенный моделью output. Сетевые ошибки,
        ошибки провайдера, прерванный вывод и нарушения схемы приводят к
        AnalysisError с безопасным сообщением и кодом.
        """
        self._calls += 1
        try:
            response = self.http.post(
                _ENDPOINT,
                headers={
                    "Authorization": f"Bearer {self.config.api_key.get_secret_value()}"
                },
                json={
                    "model": self.config.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": data.model_dump_json()},
                    ],
                    "response_format": {"type": "json_object"},
                    "thinking": {"type": "disabled"},
                    "max_tokens": self.config.max_tokens,
                    "stream": False,
                },
                timeout=self.config.timeout,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise AnalysisError(504, "llm_timeout", "DeepSeek timed out") from None
        except httpx.RequestError:
            raise AnalysisError(
                502, "llm_network_error", "Cannot reach DeepSeek"
            ) from None
        if response.status_code in (401, 403):
            raise AnalysisError(502, "llm_auth_failed", "DeepSeek rejected credentials")
        if response.status_code == 429:
            raise AnalysisError(503, "llm_rate_limited", "DeepSeek rate limit reached")
        if response.status_code == 402:
            raise AnalysisError(
                503, "llm_quota_exceeded", "DeepSeek balance is insufficient"
            )
        if not response.is_success:
            raise AnalysisError(502, "llm_upstream_error", "DeepSeek request failed")
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise invalid_output()
            # A completion can consume tokens even if its output fails validation.
            try:
                usage = DeepSeekUsage.model_validate(body.get("usage"), strict=True)
            except ValidationError:
                pass
            else:
                if usage.total_tokens == usage.prompt_tokens + usage.completion_tokens:
                    self._usage.append(usage)
            choice = body["choices"][0]
            if choice["finish_reason"] != "stop":
                raise invalid_output()
            return output.model_validate_json(choice["message"]["content"])
        except (ValueError, KeyError, TypeError, IndexError):
            raise invalid_output() from None
