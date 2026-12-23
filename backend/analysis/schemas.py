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
    model_config = ConfigDict(extra="forbid")


class AnalysisRequest(Structured):
    version_id: UUID
    requirement_version_ids: Annotated[list[UUID], Field(min_length=1, max_length=10)]

    @model_validator(mode="after")
    def distinct_versions(self) -> "AnalysisRequest":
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
    chunk_id: UUID
    content: str


class SourceExcerpt(Excerpt):
    document_id: UUID
    version_id: UUID
    source_locator: dict[str, Any]


class Citation(Structured):
    chunk_id: UUID
    document_id: UUID
    version_id: UUID
    source_locator: dict[str, Any]
    quote: Quote


class QuoteReference(Structured):
    chunk_id: UUID
    quote: Quote


class Requirement(Structured):
    number: ItemNumber
    source: Citation


class AssessmentEvidence(Structured):
    requirement_number: ItemNumber
    evidence: QuoteReference
    explanation: Explanation


class AnalysisFinding(AssessmentEvidence):
    severity: Literal["low", "medium", "high", "critical"]


class NumberedFinding(AnalysisFinding):
    number: ItemNumber


class Correction(Structured):
    finding_number: ItemNumber
    suggestion: Explanation


class Finding(Structured):
    requirement: Requirement
    evidence: Citation
    explanation: Explanation
    severity: Literal["low", "medium", "high", "critical"]
    suggested_fix: Explanation


class AssessedRequirement(Requirement):
    status: Literal["satisfied", "violated", "insufficient_evidence"]
    evidence: Citation | None = None
    explanation: Explanation | None = None

    @model_validator(mode="after")
    def require_evidence(self) -> "AssessedRequirement":
        if self.status != "insufficient_evidence" and (
            self.evidence is None or self.explanation is None
        ):
            raise ValueError("A confirmed assessment requires evidence and explanation")
        return self


class AnalysisCoverage(Structured):
    target_chunk_limit: int
    excerpt_character_limit: int
    requirement_query_count: int
    requirement_hits_per_query: int
    reviewed_requirement_chunks: int
    clipped_requirement_chunks: int
    sampled_requirement_version_ids: list[UUID]
    extracted_requirement_limit: int


class TokenUsage(Structured):
    calls: int
    calls_with_usage: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


class AnalysisReport(Structured):
    id: UUID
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
    error_code: AnalysisErrorCode | None = None
    coverage_status: Literal["partial"] = "partial"
    coverage: AnalysisCoverage | None = None
    token_usage: TokenUsage | None = None
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def read_previous_report(cls, data: Any) -> Any:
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
