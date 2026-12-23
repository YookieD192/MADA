from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_swagger_ui():
    response = client.get("/docs")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "MADA - Swagger UI" in response.text
    assert "/openapi.json" in response.text


def test_openapi_documents_main_api_contracts():
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    paths = schema["paths"]
    project = "/projects/{project_id}"
    upload = paths[f"{project}/documents"]["post"]
    file_schema = upload["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert file_schema["required"] == ["file"]
    assert file_schema["properties"]["file"]["format"] == "binary"
    assert upload["parameters"][0]["description"]
    assert {"200", "201", "413", "415"} <= upload["responses"].keys()

    search = paths[f"{project}/rag/search"]["post"]
    analysis = paths[f"{project}/analyses"]["post"]
    assert search["description"] and analysis["description"]
    assert {"409", "502", "504"} <= analysis["responses"].keys()
    assert paths[f"{project}/analyses/{{analysis_id}}"]["get"]["description"]
    assert schema["components"]["schemas"]["AnalysisReport"]["description"]


def test_redoc():
    response = client.get("/redoc")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "MADA - ReDoc" in response.text
