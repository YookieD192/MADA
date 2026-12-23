import httpx
import pytest

from frontend.api import BackendClient, BackendError


def test_frontend_preserves_failed_report_id_without_provider_details():
    report_id = "00000000-0000-0000-0000-000000000001"

    def handle(request):
        assert request.method == "POST"
        assert request.url.path == "/projects/project/analyses"
        return httpx.Response(
            502,
            json={
                "status": "failed",
                "code": "invalid_llm_output",
                "analysis_id": report_id,
                "detail": "private provider output",
            },
        )

    with httpx.Client(
        base_url="http://testserver", transport=httpx.MockTransport(handle)
    ) as http:
        with pytest.raises(BackendError, match="Ответ DeepSeek") as error:
            BackendClient(http).analyze("project", "target", ["standard"])
    assert error.value.analysis_id == report_id
    assert "private provider output" not in str(error.value)


def test_analysis_timeout_does_not_retry():
    calls = []

    def handle(request):
        calls.append(request)
        raise httpx.ReadTimeout("internal details", request=request)

    with httpx.Client(
        base_url="http://testserver", transport=httpx.MockTransport(handle)
    ) as http:
        with pytest.raises(BackendError, match="продолжить выполнение"):
            BackendClient(http).analyze("project", "target", ["standard"])
    assert len(calls) == 1
