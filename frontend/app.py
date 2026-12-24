"""Точка входа Streamlit и интерфейс работы с проектами, документами и отчётами."""

from dataclasses import dataclass, field
from math import ceil
from uuid import UUID

import streamlit as st

from backend.documents.config import MIB, load_settings
from frontend.api import BackendClient, BackendError, backend_client
from frontend.report import show_report

PAGES = ("Рабочая область", "Документы", "Анализ", "Отчёты")
PURPOSES = {"target": "Для анализа", "standard": "Нормативный"}
FORMATS = ["pdf", "docx", "txt", "md", "markdown"]


@dataclass
class Project:
    """Идентификатор проекта, имя и локальное состояние текущего сеанса Streamlit."""

    id: str
    name: str
    purposes: dict[str, str] = field(default_factory=dict)
    reports: list[str] = field(default_factory=list)

    def remember_report(self, report_id: str) -> None:
        """Добавить report_id в список открытых отчётов, пропуская дубликаты."""
        if report_id not in self.reports:
            self.reports.insert(0, report_id)


def _uuid(value: str) -> str | None:
    try:
        return str(UUID(value.strip()))
    except ValueError:
        return None


def _workspace(
    api: BackendClient, projects: dict[str, Project], project: Project | None
) -> None:
    st.title("Рабочая область")
    st.write("Подключите проект, чтобы загрузить документы и проверить требования.")
    with st.container(border=True):
        st.subheader("Подключение проекта")
        with st.form("connect_project"):
            project_input = st.text_input(
                "UUID проекта", max_chars=64, key="project_input"
            )
            name = st.text_input(
                "Название в этом сеансе", max_chars=100, key="project_name"
            )
            connect = st.form_submit_button("Открыть проект", type="primary")
        if connect:
            project_id = _uuid(project_input)
            if project_id is None:
                st.error("Введите действительный UUID проекта.")
            else:
                try:
                    api.list_documents(project_id)
                except BackendError as error:
                    st.error(str(error))
                else:
                    record = projects.setdefault(
                        project_id, Project(project_id, f"Проект {project_id[:8]}")
                    )
                    if name.strip():
                        record.name = name.strip()
                    st.session_state["next_project"] = project_id
                    st.rerun()
        st.caption("UUID выдаёт команда создания проекта на backend.")
    if project is not None:
        with st.container(border=True):
            st.subheader("Активный проект")
            st.text(project.name)
            st.code(project.id, language=None, wrap_lines=True)
            st.button(
                "Перейти к документам",
                icon=":material/folder_open:",
                on_click=_set_page,
                args=("Документы",),
            )
    with st.expander("Роли и доступ"):
        st.markdown(
            "- **Пользователь** загружает документы, запускает проверку "
            "и читает отчёт.\n"
            "- **Эксперт** просматривает цитаты, обоснования и рекомендации. "
            "Согласование и редактирование выводов пока недоступны.\n"
            "- **Администратор** создаёт проекты и настраивает сервисы через CLI. "
            "Управление пользователями и правами пока недоступно."
        )
        st.caption(
            "Приложение работает локально. Вход и разграничение ролей отсутствуют."
        )


def _upload(
    api: BackendClient, project: Project, purpose: str, max_file_bytes: int
) -> None:
    """Проверить точный размер файла перед отправкой в REST API."""
    target = purpose == "target"
    whole_mib, remaining_bytes = divmod(max_file_bytes, MIB)
    if remaining_bytes:
        limit = f"{max_file_bytes:,} байт".replace(",", " ")
    else:
        limit = f"{whole_mib} МиБ"
    with st.form(f"upload-{project.id}-{purpose}", clear_on_submit=True, border=False):
        st.caption(f"Максимальный размер файла — {limit}.")
        file = st.file_uploader(
            "Файл для анализа" if target else "Файл с требованиями",
            type=FORMATS,
            key=f"file-{purpose}",
            max_upload_size=ceil(max_file_bytes / MIB),
        )
        submitted = st.form_submit_button(
            "Загрузить документ" if target else "Загрузить требования", type="primary"
        )
    if submitted:
        if file is None:
            st.warning("Выберите файл для загрузки.")
            return
        if file.size > max_file_bytes:
            st.error(f"Превышен лимит загрузки. Допустимо не более {limit}.")
            return
        try:
            with st.spinner("Backend извлекает текст документа…"):
                version = api.upload(project.id, file.name, file.getvalue())
        except BackendError as error:
            st.error(str(error))
        else:
            document_id = version["document_id"]
            project.purposes.pop(document_id, None)
            project.purposes[document_id] = purpose
            st.success("Документ доступен в проекте.")


def _documents(api: BackendClient, project: Project) -> None:
    st.title("Документы")
    st.caption("PDF с текстовым слоем, DOCX, TXT и Markdown")
    try:
        max_file_bytes = load_settings().max_file_bytes
    except (OSError, ValueError):
        st.error("Проверьте MADA_MAX_FILE_BYTES и настройки загрузки документов.")
    else:
        with st.container(border=True):
            targets, standards = st.tabs(["Для анализа", "С требованиями"])
            with targets:
                _upload(api, project, "target", max_file_bytes)
            with standards:
                _upload(api, project, "standard", max_file_bytes)

    st.subheader("Документы проекта")
    documents = api.list_documents(project.id)
    if not documents:
        st.info("В проекте пока нет документов.")
        return
    rows = []
    for document in documents:
        version = document["latest_version"]
        rows.append(
            {
                "Файл": version["original_filename"],
                "Назначение": PURPOSES.get(project.purposes.get(document["id"]), "—"),
                "Формат": version["format"].upper(),
                "Версия": version["version_number"],
                "Фрагменты": version["chunk_count"],
            }
        )
    st.dataframe(rows, hide_index=True, width="stretch")
    if len(documents) >= 2:
        st.button(
            "Перейти к анализу",
            type="primary",
            icon=":material/play_arrow:",
            on_click=_set_page,
            args=("Анализ",),
        )


def _set_page(page: str) -> None:
    st.session_state["page"] = page


def _open_after_analysis(project: Project, report_id: str) -> None:
    project.remember_report(report_id)
    st.session_state["next_report"] = report_id
    st.session_state["next_page"] = "Отчёты"
    st.rerun()


def _analysis(api: BackendClient, project: Project) -> None:
    """Выбрать версии проекта, индексировать нормативы и запросить анализ."""
    st.title("Новый анализ")
    st.write("Сравните последнюю версию документа с выбранными нормативными версиями.")
    documents = api.list_documents(project.id)
    if len(documents) < 2:
        st.info("Загрузите целевой документ и хотя бы один нормативный документ.")
        return
    versions = {
        item["latest_version"]["id"]: item["latest_version"] for item in documents
    }

    def label(version_id: str) -> str:
        version = versions[version_id]
        return (
            f"{version['original_filename']} · v{version['version_number']}"
            f" · {version_id[:8]}"
        )

    def has_purpose(version_id: str, purpose: str) -> bool:
        return project.purposes.get(versions[version_id]["document_id"]) == purpose

    with st.container(border=True):
        options = list(versions)
        document_positions = {
            version["document_id"]: index
            for index, version in enumerate(versions.values())
        }
        default = next(
            (
                document_positions[document_id]
                for document_id, purpose in reversed(project.purposes.items())
                if purpose == "target" and document_id in document_positions
            ),
            None,
        )
        target = st.selectbox(
            "Целевой документ",
            options,
            index=default,
            format_func=label,
            key=f"target-{project.id}",
            placeholder="Выберите документ",
        )
        if target is None:
            return
        candidates = [version_id for version_id in options if version_id != target]
        defaults = [
            version_id
            for version_id in candidates
            if has_purpose(version_id, "standard")
        ]
        standards = st.multiselect(
            "Документы с требованиями",
            candidates,
            default=defaults[:10],
            max_selections=10,
            format_func=label,
            key=f"standards-{project.id}-{target}",
        )
        st.caption(
            "Backend индексирует нормативные версии и передаёт выдержки в DeepSeek. "
            "Запросы к провайдеру могут тарифицироваться."
        )
        run = st.button(
            "Запустить анализ",
            type="primary",
            key="run_analysis",
            disabled=not standards,
            icon=":material/play_arrow:",
        )
    if not run:
        return
    try:
        with st.spinner("Индексация нормативных документов…", show_time=True):
            for version_id in standards:
                api.index(project.id, version_id)
        with st.spinner("Мультиагентная проверка…", show_time=True):
            result = api.analyze(project.id, target, standards)
    except BackendError as error:
        if error.analysis_id is not None and (report_id := _uuid(error.analysis_id)):
            _open_after_analysis(project, report_id)
        st.error(str(error))
    else:
        _open_after_analysis(project, result["id"])


def _reports(api: BackendClient, project: Project) -> None:
    """Открыть сохранённый отчёт проекта по UUID или из истории сеанса."""
    st.title("Отчёты")
    report = None
    selection_key = f"reports-{project.id}"
    if next_report := st.session_state.pop("next_report", None):
        st.session_state[selection_key] = next_report
    with st.expander("Открыть отчёт по UUID", expanded=not project.reports):
        with st.form("report_lookup"):
            raw_id = st.text_input("UUID отчёта", max_chars=64, key="report_input")
            lookup = st.form_submit_button("Найти отчёт")
        if lookup:
            report_id = _uuid(raw_id)
            if report_id is None:
                st.error("Введите действительный UUID отчёта.")
            else:
                try:
                    report = api.get_report(project.id, report_id)
                except BackendError as error:
                    st.error(str(error))
                else:
                    project.remember_report(report_id)
                    st.session_state[selection_key] = report_id
    if project.reports:
        selected = st.selectbox(
            "Отчёты этого сеанса", project.reports, key=selection_key
        )
        if lookup and report is None:
            return
        show_report(
            report if report is not None else api.get_report(project.id, selected)
        )
    else:
        st.info("Запустите анализ или откройте ранее сохранённый отчёт по UUID.")


def main() -> None:
    """Настроить Streamlit и вызвать API из выбранной страницы."""
    st.set_page_config(page_title="MADA · Анализ документов", layout="wide")
    projects: dict[str, Project] = st.session_state.setdefault("projects", {})
    if next_page := st.session_state.pop("next_page", None):
        _set_page(next_page)
    if next_project := st.session_state.pop("next_project", None):
        st.session_state["active_project"] = next_project
    with st.sidebar:
        st.header("MADA")
        st.caption("Проверка документов")
        st.divider()
        page = st.radio("Разделы", PAGES, key="page")
        st.divider()
        selected = st.selectbox(
            "Активный проект",
            list(projects),
            key="active_project",
            format_func=lambda value: projects[value].name,
            placeholder="Подключите проект",
            disabled=not projects,
        )
    project = projects.get(selected)
    try:
        with backend_client() as api:
            if page == "Рабочая область":
                _workspace(api, projects, project)
            elif project is None:
                st.title(page)
                st.info("Сначала подключите проект в рабочей области.")
            elif page == "Документы":
                _documents(api, project)
            elif page == "Анализ":
                _analysis(api, project)
            else:
                _reports(api, project)
    except BackendError as error:
        st.error(str(error))


if __name__ == "__main__":
    main()
