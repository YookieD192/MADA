"""Общие структуры агентов, запросов анализа и сохраняемых отчётов."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from backend.analysis.errors import AnalysisErrorCode

Quote = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)
]
Explanation = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)
]
ItemNumber = Annotated[int, Field(strict=True, ge=1, le=8)]


class Structured(BaseModel):
    """Базовая модель со строгим набором полей."""

    model_config = ConfigDict(extra="forbid")


class AnalysisRequest(Structured):
    """Целевая версия и от одной до десяти различных нормативных версий.

    Целевая версия указывается в version_id, нормативные — в requirement_version_ids.
    Оба вида версий принадлежат проекту из параметра пути.
    """

    version_id: Annotated[UUID, Field(description="UUID проверяемой версии документа.")]
    requirement_version_ids: Annotated[
        list[UUID],
        Field(
            min_length=1,
            max_length=10,
            description="UUID нормативных версий проекта, отличных от целевой.",
        ),
    ]

    @model_validator(mode="after")
    def distinct_versions(self) -> "AnalysisRequest":
        """Проверить, что нормативные UUID уникальны и исключают целевую версию."""
        versions = set(self.requirement_version_ids)
        if (
            len(versions) != len(self.requirement_version_ids)
            or self.version_id in versions
        ):
            raise ValueError(
                "Requirement versions must be unique and exclude the target"
            )
        return self


class Excerpt(Structured):
    """Текст выдержки для агента и UUID исходного фрагмента."""

    chunk_id: UUID
    content: str


class SourceExcerpt(Excerpt):
    """Выдержка с данными версии и локатором для восстановления ссылки на оригинал."""

    document_id: UUID
    version_id: UUID
    source_locator: dict[str, Any]


class Citation(Structured):
    """Проверенная дословная цитата с UUID документа, версии, фрагмента и локатором."""

    chunk_id: UUID
    document_id: UUID
    version_id: UUID
    source_locator: dict[str, Any]
    quote: Quote


class QuoteReference(Structured):
    """Возвращаемая моделью ссылка на фрагмент и дословную цитату."""

    chunk_id: UUID
    quote: Quote


class Requirement(Structured):
    """Нумерованное требование с цитатой из нормативного источника."""

    number: ItemNumber
    source: Citation


class AssessmentEvidence(Structured):
    """Кандидат в вывод с номером требования, цитатой цели и обоснованием."""

    requirement_number: ItemNumber
    evidence: QuoteReference
    explanation: Explanation


class AnalysisFinding(AssessmentEvidence):
    """Кандидат в нарушение с уровнем критичности."""

    severity: Literal["low", "medium", "high", "critical"]


class NumberedFinding(AnalysisFinding):
    """Кандидат в нарушение с номером для других агентов."""

    number: ItemNumber


class Correction(Structured):
    """Предложение исправления для конкретного кандидата в нарушение."""

    finding_number: ItemNumber
    suggestion: Explanation


class Finding(Structured):
    """Проверенное нарушение с источниками, обоснованием и предложением исправления."""

    requirement: Requirement
    evidence: Citation
    explanation: Explanation
    severity: Literal["low", "medium", "high", "critical"]
    suggested_fix: Explanation


class AssessedRequirement(Requirement):
    """Требование со статусом satisfied, violated или insufficient_evidence.

    Подтверждённое выполнение или нарушение содержит цитату и объяснение.
    """

    status: Annotated[
        Literal["satisfied", "violated", "insufficient_evidence"],
        Field(description="Выполнение, нарушение или нехватка доказательств."),
    ]
    evidence: Citation | None = None
    explanation: Explanation | None = None

    @model_validator(mode="after")
    def require_evidence(self) -> "AssessedRequirement":
        """Отклонить подтверждённый статус, если отсутствует цитата или объяснение."""
        if self.status != "insufficient_evidence" and (
            self.evidence is None or self.explanation is None
        ):
            raise ValueError("A confirmed assessment requires evidence and explanation")
        return self


class AnalysisCoverage(Structured):
    """Лимиты и фактические показатели выборки цели и нормативных источников."""

    target_chunk_limit: int
    excerpt_character_limit: int
    requirement_query_count: int
    requirement_hits_per_query: int
    reviewed_requirement_chunks: int
    clipped_requirement_chunks: int
    sampled_requirement_version_ids: list[UUID]
    extracted_requirement_limit: int


class TokenUsage(Structured):
    """Число вызовов DeepSeek и суммы токенов по ответам с валидным usage.

    Поля сумм могут быть null, если провайдер не сообщил корректных счётчиков.
    """

    calls: int
    calls_with_usage: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


class AnalysisReport(Structured):
    """Сохранённый результат анализа или запись о сбое.

    Успешный отчёт содержит оценки требований, проверенные нарушения
    и пояснение о неполном охвате. Для сбоя указывается безопасный error_code.
    Охват и расход токенов могут отсутствовать у старых отчётов.
    """

    id: Annotated[UUID, Field(description="UUID отчёта для повторного чтения.")]
    project_id: UUID
    document_id: UUID
    version_id: UUID
    requirement_version_ids: list[UUID]
    reviewed_target_chunks: int
    total_target_chunks: int
    target_context_limited: bool
    requirements: list[AssessedRequirement]
    findings: list[Finding]
    conclusion: str
    status: Literal["completed", "failed"] = "completed"
    error_code: Annotated[
        AnalysisErrorCode | None, Field(description="Безопасный код для отчёта о сбое.")
    ] = None
    coverage_status: Literal["partial"] = "partial"
    coverage: AnalysisCoverage | None = None
    token_usage: TokenUsage | None = None
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def read_previous_report(cls, data: Any) -> Any:
        """Дополнить старый JSON статусами требований и указанием частичного охвата."""
        if not isinstance(data, dict) or "coverage_status" in data:
            return data
        # Older reports persisted only verified violations.
        findings = {entry["requirement"]["number"]: entry for entry in data["findings"]}
        requirements = []
        for requirement in data["requirements"]:
            finding = findings.get(requirement["number"])
            assessment = {**requirement, "status": "insufficient_evidence"}
            if finding is not None:
                assessment.update(
                    status="violated",
                    evidence=finding["evidence"],
                    explanation=finding["explanation"],
                )
            requirements.append(assessment)
        return {
            **data,
            "requirements": requirements,
            "conclusion": (
                f"{data['conclusion']} Анализ частичный. "
                "Нормативные требования выделялись из выдержек RAG."
            ),
        }
