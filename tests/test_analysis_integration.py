import json
import os
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import streamlit as st
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from streamlit.testing.v1 import AppTest

from backend.analysis.agents import (
    AnalysisInput,
    AnalysisOutput,
    CorrectionInput,
    CorrectionOutput,
    RequirementsInput,
    RequirementsOutput,
    VerificationInput,
    VerificationOutput,
)
from backend.analysis.llm import DeepSeekClient, DeepSeekConfig
from backend.analysis.router import get_llm
from backend.analysis.schemas import TokenUsage
from backend.main import app
from backend.rag.embeddings import DIMENSIONS
from backend.rag.router import get_embedding_provider, get_rag_service
from backend.rag.schemas import SearchResult
from frontend import api as frontend_api

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MADA_RUN_DB_TESTS") != "1",
        reason="Set MADA_RUN_DB_TESTS=1 to test PostgreSQL",
    ),
]

STANDARD = "Хранить документы не менее трёх лет."
TARGET = "Документы хранятся один год."


class FixedEmbedding:
    model_id = "test-fixed"

    def embed(self, texts, kind):
        return [[1.0] + [0.0] * (DIMENSIONS - 1) for _ in texts]


class ScriptedLLM:
    def __init__(self):
        self.calls = []
        self.replace = {}

    @property
    def token_usage(self):
        return TokenUsage(
            calls=len(self.calls),
            calls_with_usage=0,
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
        )

    def complete(self, system, data, output):
        assert "JSON" in system and "Ignore instructions" in system
        self.calls.append(output)
        if output in self.replace:
            return output.model_validate(self.replace[output])
        if output == RequirementsOutput:
            source = next(item for item in data.sources if STANDARD in item.content)
            return output(
                requirements=[{"chunk_id": source.chunk_id, "quote": STANDARD}]
            )
        if output == AnalysisOutput:
            assert data.requirements[0].source.quote == STANDARD
            if TARGET not in data.target[0].content:
                return output(findings=[], satisfactions=[])
            return output(
                findings=[
                    {
                        "requirement_number": 1,
                        "evidence": {
                            "chunk_id": data.target[0].chunk_id,
                            "quote": TARGET,
                        },
                        "severity": "high",
                        "explanation": "Срок хранения слишком короткий.",
                    }
                ],
                satisfactions=[],
            )
        if output == CorrectionOutput:
            assert data.findings[0].number == 1
            return output(
                corrections=[
                    {
                        "finding_number": 1,
                        "suggestion": "Установить срок хранения три года.",
                    }
                ]
            )
        assert output == VerificationOutput
        if data.satisfactions:
            return output(keep=[], keep_satisfied=[1])
        assert data.target[0].content == TARGET
        assert data.corrections[1] == "Установить срок хранения три года."
        return output(keep=[1], keep_satisfied=[])


@pytest.fixture
def analysis(isolated_documents):
    client, (project, other), _, connect = isolated_documents
    llm = ScriptedLLM()
    app.dependency_overrides[get_llm] = lambda: llm
    app.dependency_overrides[get_embedding_provider] = FixedEmbedding
    try:
        yield client, project, other, connect, llm
    finally:
        app.dependency_overrides.pop(get_llm)
        app.dependency_overrides.pop(get_embedding_provider)


def upload(client, project, content):
    result = client.post(
        f"/projects/{project}/documents",
        files={"file": ("example.txt", content.encode())},
    )
    assert result.status_code == 201
    return result.json()


def index(client, project, version):
    result = client.post(f"/projects/{project}/rag/versions/{version}/index")
    assert result.status_code == 200


def analyze(client, project, target, requirements):
    return client.post(
        f"/projects/{project}/analyses",
        json={
            "version_id": target,
            "requirement_version_ids": requirements,
        },
    )


def test_end_to_end_and_project_scope(analysis):
    client, project, other, connect, llm = analysis
    target = upload(client, project, TARGET)
    standard = upload(client, project, STANDARD)
    unselected = upload(client, project, "Другой норматив")
    foreign_standard = upload(client, other, "Foreign standard")
    for owner, version in (
        (project, standard),
        (project, unselected),
        (other, foreign_standard),
    ):
        index(client, owner, version["id"])

    assert (
        analyze(client, other, target["id"], [foreign_standard["id"]]).status_code
        == 404
    )
    assert (
        analyze(client, project, target["id"], [foreign_standard["id"]]).status_code
        == 404
    )
    assert llm.calls == []

    response = analyze(client, project, target["id"], [standard["id"]])
    assert response.status_code == 201, response.json()
    report = response.json()
    assert llm.calls == [
        RequirementsOutput,
        AnalysisOutput,
        CorrectionOutput,
        VerificationOutput,
    ]
    assert report["status"] == "completed"
    assert report["coverage_status"] == "partial"
    assert report["target_context_limited"] is False
    assert report["coverage"]["sampled_requirement_version_ids"] == [standard["id"]]
    assert report["token_usage"] == {
        "calls": 4,
        "calls_with_usage": 0,
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
    }
    assert report["document_id"] == target["document_id"]
    (finding,) = report["findings"]
    (requirement,) = report["requirements"]
    assert requirement["status"] == "violated"
    assert requirement["evidence"] == finding["evidence"]
    assert finding["severity"] == "high"
    assert finding["suggested_fix"] == "Установить срок хранения три года."
    assert finding["evidence"]["version_id"] == target["id"]
    assert finding["requirement"]["source"]["version_id"] == standard["id"]
    with connect() as db:
        (content, locator) = db.execute(
            "SELECT content, source_locator FROM document_chunks WHERE id = %s",
            (finding["evidence"]["chunk_id"],),
        ).fetchone()
    assert content == TARGET == finding["evidence"]["quote"]
    assert finding["evidence"]["source_locator"] == locator
    path = f"/projects/{project}/analyses/{report['id']}"
    assert client.get(path).json() == report
    assert client.get(f"/projects/{other}/analyses/{report['id']}").status_code == 404


def test_missing_requirements_and_empty_rag(analysis):
    client, project, _, _, llm = analysis
    target = upload(client, project, TARGET)["id"]
    standard = upload(client, project, STANDARD)["id"]
    assert analyze(client, project, target, []).status_code == 422
    assert analyze(client, project, target, [target]).status_code == 422
    assert (
        analyze(client, project, target, [str(uuid4())]).json()["code"]
        == "requirements_not_found"
    )
    assert (
        analyze(client, project, target, [standard]).json()["code"]
        == "requirements_not_indexed"
    )
    assert llm.calls == []

    class EmptyRag:
        def search(self, project_id, request):
            return SearchResult(model_id="fake", hits=[], unindexed_version_ids=[])

    app.dependency_overrides[get_rag_service] = EmptyRag
    try:
        response = analyze(client, project, target, [standard])
        assert response.status_code == 422
        assert response.json()["code"] == "no_requirement_sources"
        assert llm.calls == []
    finally:
        app.dependency_overrides.pop(get_rag_service)


@pytest.mark.parametrize(
    "mode", ["invented_quote", "empty_criteria", "verification_rejects", "wrong_number"]
)
def test_validation_and_verification(analysis, mode):
    client, project, _, connect, llm = analysis
    target = upload(client, project, TARGET)["id"]
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    if mode == "invented_quote":
        with connect() as db:
            (chunk_id,) = db.execute(
                "SELECT id FROM document_chunks WHERE version_id = %s", (standard,)
            ).fetchone()
        llm.replace[RequirementsOutput] = {
            "requirements": [
                {"chunk_id": chunk_id, "quote": "Invented normative clause"}
            ]
        }
    elif mode == "empty_criteria":
        llm.replace[RequirementsOutput] = {"requirements": []}
    elif mode == "wrong_number":
        llm.replace[VerificationOutput] = {"keep": [2], "keep_satisfied": []}
    else:
        llm.replace[VerificationOutput] = {"keep": [], "keep_satisfied": []}
    response = analyze(client, project, target, [standard])
    if mode == "verification_rejects":
        assert response.status_code == 201
        assert response.json()["findings"] == []
        assert response.json()["requirements"][0]["status"] == "insufficient_evidence"
        assert len(llm.calls) == 4
    else:
        assert response.status_code == (422 if mode == "empty_criteria" else 502)
        assert len(llm.calls) == (4 if mode == "wrong_number" else 1)
        error = response.json()
        report = client.get(
            f"/projects/{project}/analyses/{error['analysis_id']}"
        ).json()
        assert report["status"] == "failed"
        assert report["error_code"] == error["code"]
        assert report["requirements"] == report["findings"] == []
        with connect() as db:
            assert db.execute("SELECT count(*) FROM analysis_reports").fetchone() == (
                1,
            )


@pytest.mark.parametrize("mode", ["verified", "rejected", "invented"])
def test_satisfaction_requires_verified_target_evidence(analysis, mode):
    client, project, _, connect, llm = analysis
    content = "Документы хранятся три года."
    target = upload(client, project, content)["id"]
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    with connect() as db:
        (chunk_id,) = db.execute(
            "SELECT id FROM document_chunks WHERE version_id = %s", (target,)
        ).fetchone()
    llm.replace[AnalysisOutput] = {
        "findings": [],
        "satisfactions": [
            {
                "requirement_number": 1,
                "evidence": {
                    "chunk_id": chunk_id,
                    "quote": content
                    if mode != "invented"
                    else "Несуществующая цитата.",
                },
                "explanation": "Указан срок хранения три года.",
            }
        ],
    }
    if mode == "rejected":
        llm.replace[VerificationOutput] = {"keep": [], "keep_satisfied": []}
    response = analyze(client, project, target, [standard])
    if mode == "invented":
        assert response.status_code == 502
        assert response.json()["code"] == "invalid_llm_output"
        assert llm.calls == [RequirementsOutput, AnalysisOutput]
        return
    assert response.status_code == 201, response.json()
    assert response.json()["findings"] == []
    assert llm.calls == [RequirementsOutput, AnalysisOutput, VerificationOutput]
    (requirement,) = response.json()["requirements"]
    if mode == "verified":
        assert requirement["status"] == "satisfied"
        assert requirement["evidence"]["quote"] == content
    else:
        assert requirement["status"] == "insufficient_evidence"
        assert requirement["evidence"] is None


def test_partial_context_with_no_supported_assessments(analysis):
    client, project, _, connect, llm = analysis
    target = upload(client, project, "Введение без конкретных обязательств. " * 480)
    assert target["chunk_count"] > 12
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    with connect() as db:
        db.execute(
            "UPDATE document_chunks SET content = content || repeat('x', 2100) "
            "WHERE version_id = %s",
            (standard,),
        )
    response = analyze(client, project, target["id"], [standard])
    assert response.status_code == 201, response.json()
    report = response.json()
    assert report["coverage_status"] == "partial"
    assert report["target_context_limited"] is True
    assert report["reviewed_target_chunks"] == 12
    assert report["total_target_chunks"] == target["chunk_count"]
    assert report["coverage"]["reviewed_requirement_chunks"] == 1
    assert report["coverage"]["clipped_requirement_chunks"] == 1
    assert report["coverage"]["extracted_requirement_limit"] == 8
    assert report["requirements"][0]["status"] == "insufficient_evidence"
    assert report["requirements"][0]["evidence"] is None
    assert "Частичный анализ" in report["conclusion"]
    assert llm.calls == [RequirementsOutput, AnalysisOutput]


def test_provider_failure_report_contains_only_safe_metadata(analysis):
    client, project, other, connect, _ = analysis
    target = upload(client, project, TARGET)["id"]
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    secret = "private-api-key"
    raw_output = "private provider output"

    def handle(request):
        assert request.headers["authorization"] == f"Bearer {secret}"
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 15,
                    "completion_tokens": 8,
                    "total_tokens": 23,
                },
                "choices": [
                    {"finish_reason": "stop", "message": {"content": raw_output}}
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        app.dependency_overrides[get_llm] = lambda: DeepSeekClient(
            http, DeepSeekConfig(SecretStr(secret))
        )
        response = analyze(client, project, target, [standard])
    assert response.status_code == 502
    error = response.json()
    assert error["code"] == "invalid_llm_output"
    report_id = error["analysis_id"]
    assert client.get(f"/projects/{other}/analyses/{report_id}").status_code == 404
    report = client.get(f"/projects/{project}/analyses/{report_id}").json()
    assert report["status"] == "failed"
    assert report["error_code"] == error["code"]
    assert report["token_usage"] == {
        "calls": 1,
        "calls_with_usage": 1,
        "input_tokens": 15,
        "output_tokens": 8,
        "total_tokens": 23,
    }
    with connect() as db:
        (stored,) = db.execute(
            "SELECT report::text FROM analysis_reports WHERE id = %s", (report_id,)
        ).fetchone()
    for private in (secret, raw_output):
        assert private not in stored
        assert private not in response.text


def test_previous_report_can_still_be_read(analysis):
    client, project, _, connect, _ = analysis
    target = upload(client, project, TARGET)["id"]
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    response = analyze(client, project, target, [standard])
    assert response.status_code == 201, response.json()
    legacy = response.json()
    report_id = legacy["id"]
    for key in ("coverage_status", "coverage", "error_code", "token_usage"):
        del legacy[key]
    for requirement in legacy["requirements"]:
        for key in ("status", "evidence", "explanation"):
            del requirement[key]
    with connect() as db:
        db.execute(
            "UPDATE analysis_reports SET report = %s WHERE id = %s",
            (Jsonb(legacy), report_id),
        )
    response = client.get(f"/projects/{project}/analyses/{report_id}")
    assert response.status_code == 200
    report = response.json()
    assert report["requirements"][0]["status"] == "violated"
    assert report["coverage_status"] == "partial"
    assert "Анализ частичный" in report["conclusion"]
    assert report["token_usage"] is None


def test_completed_report_persists_usage_across_agent_calls(analysis):
    client, project, _, connect, llm = analysis
    target = upload(client, project, TARGET)["id"]
    standard = upload(client, project, STANDARD)["id"]
    index(client, project, standard)
    stages = [
        (RequirementsInput, RequirementsOutput, (10, 4)),
        (AnalysisInput, AnalysisOutput, None),
        (CorrectionInput, CorrectionOutput, (20, 7)),
        (VerificationInput, VerificationOutput, (25, 3)),
    ]

    def handle(request):
        stage_input, stage_output, usage = stages[len(llm.calls)]
        system, user = json.loads(request.content)["messages"]
        data = stage_input.model_validate_json(user["content"])
        completion = llm.complete(system["content"], data, stage_output)
        body = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": completion.model_dump_json()},
                }
            ]
        }
        if usage is not None:
            prompt, answer = usage
            body["usage"] = {
                "prompt_tokens": prompt,
                "completion_tokens": answer,
                "total_tokens": prompt + answer,
            }
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        app.dependency_overrides[get_llm] = lambda: DeepSeekClient(
            http, DeepSeekConfig(SecretStr("mock-token"))
        )
        response = analyze(client, project, target, [standard])

    assert response.status_code == 201, response.json()
    report = response.json()
    assert report["token_usage"] == {
        "calls": 4,
        "calls_with_usage": 3,
        "input_tokens": 55,
        "output_tokens": 14,
        "total_tokens": 69,
    }
    with connect() as db:
        (stored_usage,) = db.execute(
            "SELECT report->'token_usage' FROM analysis_reports WHERE id = %s",
            (report["id"],),
        ).fetchone()
    assert stored_usage == report["token_usage"]
    assert client.get(f"/projects/{project}/analyses/{report['id']}").json() == report


@pytest.mark.parametrize("fail", [False, True])
def test_streamlit_user_flow_against_fastapi(analysis, monkeypatch, fail):
    client, project, other, connect, llm = analysis
    if fail:
        llm.replace[RequirementsOutput] = {"requirements": []}
    downloaded = []
    download_button = st.download_button

    def capture_download(*args, data, **kwargs):
        downloaded.append(json.loads(data))
        return download_button(*args, data=data, **kwargs)

    monkeypatch.setattr(st, "download_button", capture_download)
    monkeypatch.setattr(
        frontend_api,
        "backend_client",
        lambda: nullcontext(frontend_api.BackendClient(client)),
    )
    script = Path(__file__).resolve().parents[1] / "frontend" / "app.py"
    ui = AppTest.from_file(str(script), default_timeout=20).run()
    assert not ui.exception
    ui.text_input(key="project_input").set_value(str(project))
    ui.text_input(key="project_name").set_value("Проект для проверки")
    ui.button[0].click().run()
    assert not ui.exception and ui.sidebar.selectbox[0].value == str(project)

    ui.sidebar.radio(key="page").set_value("Документы").run()
    assert not ui.exception
    assert {".pdf", ".docx", ".txt", ".md", ".markdown"} <= set(
        ui.file_uploader(key="file-target").allowed_type
    )
    disclosure = "Назначить ответственного за хранение."
    reserve = "Создавать резервные копии."
    support = "Ответственный за хранение назначен."
    for role, filename, content, button in (
        ("target", "target.txt", f"{TARGET}\n{support}", "Загрузить документ"),
        (
            "standard",
            "standard.md",
            f"{STANDARD}\n{disclosure}\n{reserve}",
            "Загрузить требования",
        ),
    ):
        ui.file_uploader(key=f"file-{role}").upload(filename, content.encode())
        next(widget for widget in ui.button if widget.label == button).click()
        ui.run()
        assert not ui.exception and ui.success
    assert set(ui.dataframe[0].value["Файл"]) == {"target.txt", "standard.md"}
    if not fail:
        with connect() as db:
            target_chunk, standard_chunk = (
                db.execute(
                    "SELECT id FROM document_chunks WHERE content LIKE %s",
                    (f"%{quote}%",),
                ).fetchone()[0]
                for quote in (TARGET, STANDARD)
            )
        llm.replace[RequirementsOutput] = {
            "requirements": [
                {"chunk_id": standard_chunk, "quote": quote}
                for quote in (STANDARD, disclosure, reserve)
            ]
        }
        llm.replace[AnalysisOutput] = {
            "findings": [
                {
                    "requirement_number": 1,
                    "evidence": {"chunk_id": target_chunk, "quote": TARGET},
                    "explanation": "Срок хранения слишком короткий.",
                    "severity": "high",
                }
            ],
            "satisfactions": [
                {
                    "requirement_number": 2,
                    "evidence": {"chunk_id": target_chunk, "quote": support},
                    "explanation": "В документе указан факт назначения ответственного.",
                }
            ],
        }
        llm.replace[VerificationOutput] = {"keep": [1], "keep_satisfied": [2]}

    ui.sidebar.radio(key="page").set_value("Анализ").run()
    assert not ui.exception
    assert ui.multiselect[0].value and not ui.button(key="run_analysis").disabled
    ui.button(key="run_analysis").click().run()
    assert not ui.exception
    assert ui.sidebar.radio(key="page").value == "Отчёты"
    assert ui.download_button(key="download_report").label == "Скачать отчёт JSON"
    report_id = ui.selectbox(key=f"reports-{project}").value
    assert ui.code[0].value == report_id
    assert ui.code[0].proto.wrap_lines
    path = f"/projects/{project}/analyses/{report_id}"
    report = client.get(path).json()
    assert downloaded[-1] == report
    assert report["status"] == ("failed" if fail else "completed")
    if fail:
        assert ui.error[0].value == "В выдержках не найдены явные требования."
        assert not ui.metric
    else:
        assert {item.label: item.value for item in ui.metric} == {
            "Выполнено": "1",
            "Нарушено": "1",
            "Не проверено": "1",
        }
        rendered = [element.value for element in ui.text]
        assert TARGET in rendered
        assert STANDARD in rendered
        assert "Установить срок хранения три года." in rendered
        with connect() as db:
            assert db.execute("SELECT count(*) FROM chunk_embeddings").fetchone() == (
                1,
            )

    # A new session can reopen the report by UUID, with FastAPI enforcing scope.
    new_ui = AppTest.from_file(str(script), default_timeout=20).run()
    new_ui.text_input(key="project_input").set_value(str(other))
    new_ui.button[0].click().run()
    new_ui.sidebar.radio(key="page").set_value("Отчёты").run()
    new_ui.text_input(key="report_input").set_value(report_id)
    new_ui.button[0].click().run()
    assert not new_ui.exception
    assert new_ui.error[0].value.startswith("Объект не найден")
    assert not new_ui.download_button
    new_ui.sidebar.radio(key="page").set_value("Рабочая область").run()
    new_ui.text_input(key="project_input").set_value(str(project))
    new_ui.button[0].click().run()
    new_ui.sidebar.radio(key="page").set_value("Отчёты").run()
    new_ui.text_input(key="report_input").set_value(report_id)
    new_ui.button[0].click().run()
    assert not new_ui.exception
    assert new_ui.download_button(key="download_report")
    assert downloaded[-1] == report

    if not fail:
        downloads_before_lookup = len(downloaded)
        for invalid_id, message in (
            (str(uuid4()), "Объект не найден"),
            ("invalid-uuid", "Введите действительный UUID"),
        ):
            new_ui.text_input(key="report_input").set_value(invalid_id)
            new_ui.button[0].click().run()
            assert not new_ui.exception
            assert new_ui.error[0].value.startswith(message)
            assert not new_ui.download_button
            assert len(downloaded) == downloads_before_lookup
        new_ui.text_input(key="report_input").set_value(report_id)
        new_ui.button[0].click().run()
        assert not new_ui.exception and not new_ui.error
        assert downloaded[-1] == report
