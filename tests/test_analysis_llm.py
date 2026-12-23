import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.analysis.agents import RequirementsInput, RequirementsOutput
from backend.analysis.errors import AnalysisError
from backend.analysis.llm import DeepSeekClient, DeepSeekConfig
from backend.main import app


def completion(content, reason="stop"):
    return {"choices": [{"finish_reason": reason, "message": {"content": content}}]}


def run_client(handler):
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = DeepSeekClient(
            http, DeepSeekConfig(SecretStr("mock-token"), "test-model", 8, 200)
        )
        return client.complete(
            "Return JSON", RequirementsInput(sources=[]), RequirementsOutput
        )


def test_deepseek_client_contract():
    def handle(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == "Bearer mock-token"
        assert request.extensions["timeout"]["read"] == 8
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert payload["max_tokens"] == 200
        assert payload["response_format"] == {"type": "json_object"}
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["messages"] == [
            {"role": "system", "content": "Return JSON"},
            {"role": "user", "content": '{"sources":[]}'},
        ]
        return httpx.Response(200, json=completion('{"requirements":[]}'))

    assert run_client(handle).requirements == []


def test_usage_aggregates_only_valid_counters():
    valid = {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11}
    body = completion('{"requirements":[]}')
    responses = iter(
        [
            body,
            {**body, "usage": valid},
            {**body, "usage": {**valid, "prompt_tokens": "8"}},
            {**body, "usage": {**valid, "total_tokens": 10}},
            {**completion("invalid JSON"), "usage": valid},
        ]
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=next(responses))
    )
    with httpx.Client(transport=transport) as http:
        client = DeepSeekClient(http, DeepSeekConfig(SecretStr("mock-token")))
        for _ in range(4):
            assert (
                client.complete(
                    "Return JSON", RequirementsInput(sources=[]), RequirementsOutput
                ).requirements
                == []
            )
            if client.token_usage.calls == 1:
                assert client.token_usage.calls_with_usage == 0
                assert client.token_usage.total_tokens is None
        with pytest.raises(AnalysisError, match="invalid answer"):
            client.complete(
                "Return JSON", RequirementsInput(sources=[]), RequirementsOutput
            )
    assert client.token_usage.model_dump() == {
        "calls": 5,
        "calls_with_usage": 2,
        "input_tokens": 16,
        "output_tokens": 6,
        "total_tokens": 22,
    }


@pytest.mark.parametrize(
    ("upstream", "status", "code"),
    [
        (401, 502, "llm_auth_failed"),
        (403, 502, "llm_auth_failed"),
        (402, 503, "llm_quota_exceeded"),
        (429, 503, "llm_rate_limited"),
        (500, 502, "llm_upstream_error"),
        (307, 502, "llm_upstream_error"),
    ],
)
def test_provider_errors_are_sanitized_and_not_retried(upstream, status, code):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(
            upstream,
            text="private upstream body",
            headers={"Location": "https://example.test/"},
        )

    with pytest.raises(AnalysisError) as error:
        run_client(handle)
    assert (error.value.status_code, error.value.code) == (status, code)
    assert "private upstream body" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("exception", "status", "code"),
    [
        (httpx.ReadTimeout, 504, "llm_timeout"),
        (httpx.ConnectError, 502, "llm_network_error"),
    ],
)
def test_transport_errors(exception, status, code):
    def handle(request):
        raise exception("private network details", request=request)

    with pytest.raises(AnalysisError) as error:
        run_client(handle)
    assert (error.value.status_code, error.value.code) == (status, code)
    assert "private network details" not in str(error.value)


@pytest.mark.parametrize(
    "body",
    [
        {},
        completion("   "),
        completion("invalid JSON"),
        completion('{"requirements":[{"quote":"invented"}]}'),
        completion('{"requirements":[],"extra":true}'),
        completion('{"requirements":[]}', reason="length"),
    ],
)
def test_invalid_output(body):
    with pytest.raises(AnalysisError) as error:
        run_client(lambda request: httpx.Response(200, json=body))
    assert error.value.code == "invalid_llm_output"


def test_config_from_env(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(AnalysisError) as error:
        DeepSeekConfig.from_env()
    assert error.value.code == "missing_api_key"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-token")
    monkeypatch.setenv("DEEPSEEK_MODEL", "test-model")
    monkeypatch.setenv("DEEPSEEK_TIMEOUT", "12")
    monkeypatch.setenv("DEEPSEEK_MAX_TOKENS", "99")
    config = DeepSeekConfig.from_env()
    assert (config.model, config.timeout, config.max_tokens) == ("test-model", 12, 99)
    assert "mock-token" not in repr(config)
    monkeypatch.setenv("DEEPSEEK_TIMEOUT", "nan")
    with pytest.raises(AnalysisError) as error:
        DeepSeekConfig.from_env()
    assert error.value.code == "invalid_llm_config"


def test_analysis_api_reports_missing_key_without_contacting_deepseek(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    project = "00000000-0000-0000-0000-000000000001"
    with TestClient(app) as client:
        response = client.post(
            f"/projects/{project}/analyses",
            json={
                "version_id": "00000000-0000-0000-0000-000000000002",
                "requirement_version_ids": ["00000000-0000-0000-0000-000000000003"],
            },
        )
    assert response.status_code == 503
    assert response.json()["status"] == "failed"
    assert response.json()["code"] == "missing_api_key"
