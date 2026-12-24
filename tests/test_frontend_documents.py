from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from backend.documents import config
from frontend import api as frontend_api

APP = Path(__file__).resolve().parents[1] / "frontend" / "app.py"


class ProjectFiles:
    def __init__(self):
        self.uploads = []
        self.documents = {}

    def list_documents(self, project_id):
        return [
            {"id": version["document_id"], "latest_version": version}
            for version in self.documents.get(project_id, {}).values()
        ]

    def upload(self, project_id, filename, content):
        self.uploads.append((project_id, filename, content))
        return self.documents.setdefault(project_id, {}).setdefault(
            content,
            {
                "id": str(uuid4()),
                "document_id": str(uuid4()),
                "original_filename": filename,
                "format": "txt",
                "version_number": 1,
                "chunk_count": 1,
            },
        )


@pytest.fixture
def projects(monkeypatch, tmp_path):
    api = ProjectFiles()
    monkeypatch.setattr(frontend_api, "backend_client", lambda: nullcontext(api))
    monkeypatch.setattr(config, "_PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("MADA_MAX_FILE_BYTES", raising=False)
    return api, str(uuid4()), str(uuid4())


def connect(app, project):
    app.sidebar.radio(key="page").set_value("Рабочая область").run()
    app.text_input(key="project_input").set_value(project)
    next(
        widget for widget in app.button if widget.label == "Открыть проект"
    ).click().run()
    assert not app.exception


def docs(app):
    return app.sidebar.radio(key="page").set_value("Документы").run()


def upload(app, role, name, content):
    app.file_uploader[role].upload(name, content)
    label = ("Загрузить документ", "Загрузить требования")[role]
    next(widget for widget in app.button if widget.label == label).click().run()
    assert not app.exception


def test_upload_limit_before_sending_to_backend(projects, monkeypatch):
    api, project, _ = projects
    app = AppTest.from_file(str(APP)).run()
    connect(app, project)
    docs(app)
    assert [widget.proto.max_upload_size_mb for widget in app.file_uploader] == [20, 20]

    monkeypatch.setenv("MADA_MAX_FILE_BYTES", "10")
    app.run()
    assert [widget.proto.max_upload_size_mb for widget in app.file_uploader] == [1, 1]
    upload(app, 0, "oversize.txt", b"01234567890")
    assert not api.uploads
    assert "Превышен лимит загрузки" in app.error[0].value
    upload(app, 1, "boundary.txt", b"0123456789")
    assert api.uploads == [(project, "boundary.txt", b"0123456789")]


def test_project_switch_does_not_transfer_pending_upload(projects):
    api, first, second = projects
    app = AppTest.from_file(str(APP)).run()
    connect(app, first)
    connect(app, second)
    app.sidebar.selectbox(key="active_project").set_value(first).run()
    docs(app)
    app.file_uploader[0].upload("first-project-draft.txt", b"belongs to first")
    app.sidebar.selectbox(key="active_project").set_value(second).run()
    assert not app.exception
    assert app.file_uploader[0].value is None
    assert not api.uploads


def test_latest_marked_target_and_manual_selection_in_new_session(projects):
    api, first, second = projects
    app = AppTest.from_file(str(APP)).run()
    connect(app, second)
    docs(app)
    upload(app, 0, "other-target.txt", b"other target")
    upload(app, 1, "other-standard.txt", b"other standard")

    connect(app, first)
    docs(app)
    upload(app, 0, "first.txt", b"first")
    upload(app, 0, "second.txt", b"second")
    upload(app, 1, "standard.txt", b"standard")
    target_id = api.documents[first][b"second"]["id"]
    standard_id = api.documents[first][b"standard"]["id"]
    app.sidebar.radio(key="page").set_value("Анализ").run()
    assert app.selectbox(key=f"target-{first}").value == target_id
    assert app.multiselect[0].value == [standard_id]

    app.sidebar.selectbox(key="active_project").set_value(second).run()
    assert (
        app.selectbox(key=f"target-{second}").value
        == api.documents[second][b"other target"]["id"]
    )
    assert app.multiselect[0].value == [api.documents[second][b"other standard"]["id"]]
    app.sidebar.selectbox(key="active_project").set_value(first).run()
    assert app.selectbox(key=f"target-{first}").value == target_id
    assert app.multiselect[0].value == [standard_id]
    docs(app)
    upload(app, 0, "first.txt", b"first")
    app.sidebar.radio(key="page").set_value("Анализ").run()
    assert (
        app.selectbox(key=f"target-{first}").value
        == api.documents[first][b"first"]["id"]
    )

    fresh = AppTest.from_file(str(APP)).run()
    connect(fresh, first)
    fresh.sidebar.radio(key="page").set_value("Анализ").run()
    assert fresh.selectbox(key=f"target-{first}").value is None
    assert not fresh.multiselect
    fresh.selectbox(key=f"target-{first}").set_value(target_id).run()
    assert fresh.multiselect[0].value == []
    assert {label.split(" · ")[0] for label in fresh.multiselect[0].options} == {
        "first.txt",
        "standard.txt",
    }
    fresh.multiselect[0].set_value([standard_id]).run()
    assert not fresh.button(key="run_analysis").disabled
