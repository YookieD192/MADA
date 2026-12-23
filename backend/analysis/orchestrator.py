"""Координация выборки, четырёх агентов, проверки цитат и записи отчёта."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from backend.analysis.agents import (
    REQUIREMENT_LIMIT,
    AnalysisAgent,
    AnalysisInput,
    AnalysisOutput,
    CorrectionAgent,
    CorrectionInput,
    RequirementsAgent,
    RequirementsInput,
    VerificationAgent,
    VerificationInput,
)
from backend.analysis.errors import AnalysisError
from backend.analysis.llm import JsonLLM, invalid_output
from backend.analysis.repository import EXCERPT_LIMIT, TARGET_CHUNK_LIMIT, repository
from backend.analysis.schemas import (
    AnalysisCoverage,
    AnalysisReport,
    AnalysisRequest,
    AssessedRequirement,
    Citation,
    Excerpt,
    Finding,
    NumberedFinding,
    QuoteReference,
    Requirement,
    SourceExcerpt,
)
from backend.rag.exceptions import RagError
from backend.rag.schemas import SearchHit, SearchRequest
from backend.rag.service import RagService

REQUIREMENT_HITS_PER_QUERY = 4


def _excerpts(sources: list[SourceExcerpt]) -> list[Excerpt]:
    return [Excerpt(chunk_id=item.chunk_id, content=item.content) for item in sources]


def _resolve(reference: QuoteReference, sources: dict[UUID, SourceExcerpt]) -> Citation:
    """Сопоставить цитату с переданным фрагментом и вернуть её координаты.

    Ссылка за пределами выборки или недословная цитата приводят к AnalysisError.
    """
    source = sources.get(reference.chunk_id)
    if source is None or reference.quote not in source.content:
        raise invalid_output()
    return Citation(
        chunk_id=source.chunk_id,
        document_id=source.document_id,
        version_id=source.version_id,
        source_locator=source.source_locator,
        quote=reference.quote,
    )


class AnalysisOrchestrator:
    """Оркестратор анализа с сервисом поиска rag и JSON-клиентом llm."""

    def __init__(self, rag: RagService, llm: JsonLLM) -> None:
        self.rag = rag
        self.llm = llm

    def _requirements_context(
        self,
        project_id: UUID,
        version_ids: list[UUID],
        target: list[SourceExcerpt],
    ) -> tuple[list[SourceExcerpt], AnalysisCoverage]:
        # Search sampled target topics and explicit normative language.
        """Отобрать через RAG нормативные выдержки из version_ids проекта project_id.

        Использует темы из начала выборки target и запрос об обязательствах.
        Возвращает выдержки и сведения об охвате. Неизвестная или неиндексированная
        версия и сбой поиска приводят к AnalysisError.
        """
        queries = [item.content[:100].strip() for item in target[:3]]
        queries.append(
            "Обязательные требования, критерии, ограничения, запреты и нормы"
        )
        unique_queries = list(dict.fromkeys(filter(None, queries)))
        hits: dict[UUID, SearchHit] = {}
        for query in unique_queries:
            try:
                result = self.rag.search(
                    project_id,
                    SearchRequest(
                        version_ids=version_ids,
                        query=query,
                        limit=REQUIREMENT_HITS_PER_QUERY,
                    ),
                )
            except RagError as error:
                if error.status_code == 404:
                    raise AnalysisError(
                        404, "requirements_not_found", "Requirement version not found"
                    ) from None
                raise AnalysisError(
                    503, "rag_unavailable", "Requirements search unavailable"
                ) from None
            if result.unindexed_version_ids:
                raise AnalysisError(
                    409,
                    "requirements_not_indexed",
                    "Index all requirement versions first",
                )
            for hit in result.hits:
                if hit.version_id not in version_ids:
                    raise AnalysisError(
                        503, "rag_unavailable", "Invalid retrieval scope"
                    )
                hits.setdefault(hit.chunk_id, hit)
        sources = [
            SourceExcerpt(
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                version_id=hit.version_id,
                source_locator=hit.source_locator,
                content=hit.content[:EXCERPT_LIMIT],
            )
            for hit in hits.values()
        ]
        sampled_versions = {item.version_id for item in sources}
        return sources, AnalysisCoverage(
            target_chunk_limit=TARGET_CHUNK_LIMIT,
            excerpt_character_limit=EXCERPT_LIMIT,
            requirement_query_count=len(unique_queries),
            requirement_hits_per_query=REQUIREMENT_HITS_PER_QUERY,
            reviewed_requirement_chunks=len(sources),
            clipped_requirement_chunks=sum(
                len(hit.content) > EXCERPT_LIMIT for hit in hits.values()
            ),
            sampled_requirement_version_ids=[
                version_id
                for version_id in version_ids
                if version_id in sampled_versions
            ],
            extracted_requirement_limit=REQUIREMENT_LIMIT,
        )

    def run(self, project_id: UUID, request: AnalysisRequest) -> AnalysisReport:
        """Выполнить анализ request в пределах project_id и сохранить AnalysisReport.

        Загружает ограниченный целевой контекст, выделяет требования, проверяет
        выводы агентов и записывает охват выборки и статистику токенов.
        После определения цели при сбое сохраняет отчёт failed, если запись
        возможна, и возбуждает AnalysisError с UUID сохранённого отчёта.
        """
        with repository() as db:
            document_id, total, target, limited = db.target(
                project_id, request.version_id
            )
        report_id = uuid4()
        coverage = None
        error = None
        try:
            if not target:
                raise AnalysisError(
                    409, "target_has_no_chunks", "Target version has no text"
                )
            sources, coverage = self._requirements_context(
                project_id, request.requirement_version_ids, target
            )
            requirements, findings = self._assess(target, sources)
        except AnalysisError as failure:
            error = failure
        except Exception:
            error = AnalysisError(500, "analysis_internal_error", "Analysis failed")

        if error is not None:
            requirements, findings = [], []
            conclusion = "Анализ завершился ошибкой. Результаты проверки отсутствуют."
        else:
            scope = f"Рассмотрено фрагментов цели: {len(target)} из {total}."
            if limited:
                scope += " Контекст цели ограничен числом или длиной фрагментов."
            satisfied = sum(item.status == "satisfied" for item in requirements)
            violated = sum(item.status == "violated" for item in requirements)
            unknown = len(requirements) - satisfied - violated
            conclusion = (
                f"Частичный анализ. {scope} "
                "Нормативные требования выделены из выборки RAG. "
                f"Выполнено требований: {satisfied}. Нарушено: {violated}. "
                f"Недостаточно доказательств: {unknown}."
            )
        report = AnalysisReport(
            id=report_id,
            project_id=project_id,
            document_id=document_id,
            version_id=request.version_id,
            requirement_version_ids=request.requirement_version_ids,
            reviewed_target_chunks=len(target),
            total_target_chunks=total,
            target_context_limited=limited,
            requirements=requirements,
            findings=findings,
            conclusion=conclusion,
            status="failed" if error is not None else "completed",
            error_code=error.code if error is not None else None,
            coverage_status="partial",
            coverage=coverage,
            token_usage=self.llm.token_usage,
            created_at=datetime.now(UTC),
        )
        with repository() as db:
            db.save(report)
        if error is not None:
            error.analysis_id = report_id
            raise error from None
        return report

    def _assess(
        self, target: list[SourceExcerpt], sources: list[SourceExcerpt]
    ) -> tuple[list[AssessedRequirement], list[Finding]]:
        """Выделить проверяемые требования и сопоставить их с целевыми выдержками.

        Возвращает оценки требований и проверенные несоответствия. Отсутствие
        нормативных выдержек или явных требований приводит к AnalysisError.
        """
        if not sources:
            raise AnalysisError(
                422, "no_requirement_sources", "No requirement excerpts found"
            )
        parsed = RequirementsAgent().run(
            self.llm, RequirementsInput(sources=_excerpts(sources))
        )
        citations = {item.chunk_id: item for item in sources}
        requirements = [
            Requirement(number=number, source=_resolve(item, citations))
            for number, item in enumerate(parsed.requirements, start=1)
        ]
        if not requirements:
            raise AnalysisError(
                422, "no_requirements", "No explicit requirements found"
            )

        analysis = AnalysisAgent().run(
            self.llm, AnalysisInput(target=_excerpts(target), requirements=requirements)
        )
        return self._review(requirements, target, analysis)

    def _review(
        self,
        requirements: list[Requirement],
        target: list[SourceExcerpt],
        analysis: AnalysisOutput,
    ) -> tuple[list[AssessedRequirement], list[Finding]]:
        """Проверить цитаты кандидатов, подготовить правки и перепроверить выводы."""
        by_number = {item.number: item for item in requirements}
        sources = {item.chunk_id: item for item in target}
        numbered = [
            NumberedFinding(number=number, **item.model_dump())
            for number, item in enumerate(analysis.findings, start=1)
        ]
        citations = {}
        for item in numbered:
            if item.requirement_number not in by_number:
                raise invalid_output()
            citations[item.number] = _resolve(item.evidence, sources)

        satisfied = {}
        for item in analysis.satisfactions:
            number = item.requirement_number
            if number not in by_number or number in satisfied:
                raise invalid_output()
            satisfied[number] = (_resolve(item.evidence, sources), item.explanation)

        if not numbered and not satisfied:
            return self._assess_requirements(requirements, [], {}), []

        corrections = {}
        if numbered:
            corrections = CorrectionAgent().run(
                self.llm, CorrectionInput(requirements=requirements, findings=numbered)
            )
        kept = VerificationAgent().run(
            self.llm,
            VerificationInput(
                requirements=requirements,
                target=_excerpts(target),
                findings=numbered,
                corrections=corrections,
                satisfactions=analysis.satisfactions,
            ),
        )
        findings = [
            Finding(
                requirement=by_number[item.requirement_number],
                evidence=citations[item.number],
                explanation=item.explanation,
                severity=item.severity,
                suggested_fix=corrections[item.number],
            )
            for item in numbered
            if item.number in kept.keep
        ]
        return self._assess_requirements(
            requirements,
            findings,
            {number: satisfied[number] for number in kept.keep_satisfied},
        ), findings

    @staticmethod
    def _assess_requirements(
        requirements: list[Requirement],
        findings: list[Finding],
        satisfied: dict[int, tuple[Citation, str]],
    ) -> list[AssessedRequirement]:
        """Назначить статусы по доказательствам с приоритетом нарушений."""
        violations = {}
        for finding in findings:
            violations.setdefault(finding.requirement.number, finding)
        assessments = []
        for requirement in requirements:
            status = "insufficient_evidence"
            evidence = explanation = None
            if finding := violations.get(requirement.number):
                status = "violated"
                evidence, explanation = finding.evidence, finding.explanation
            elif support := satisfied.get(requirement.number):
                status = "satisfied"
                evidence, explanation = support
            assessments.append(
                AssessedRequirement(
                    number=requirement.number,
                    source=requirement.source,
                    status=status,
                    evidence=evidence,
                    explanation=explanation,
                )
            )
        return assessments
