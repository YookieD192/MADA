"""Показ результатов, источников, охвата анализа и экспорт ответа API."""

import json
from collections import Counter

import streamlit as st

from frontend.api import error_message

STATUSES = {
    "satisfied": "Выполнено",
    "violated": "Нарушено",
    "insufficient_evidence": "Не проверено",
}
SEVERITIES = {
    "low": "низкая",
    "medium": "средняя",
    "high": "высокая",
    "critical": "критическая",
}


def _location(locator: dict) -> str:
    """Представить координаты страницы, абзаца, ячейки или строк в читаемом виде."""
    if "page" in locator:
        return f"Страница {locator['page']}"
    if "paragraph" in locator:
        parts = [
            f"Таблица {cell['table']}, строка {cell['row']}, столбец {cell['column']}"
            for cell in locator.get("cells", [])
        ]
        return " · ".join([*parts, f"Абзац {locator['paragraph']}"])
    if "line_start" in locator:
        return f"Строки {locator['line_start']}–{locator['line_end']}"
    return "Фрагмент документа"


def _citation(title: str, citation: dict | None) -> None:
    if citation is None:
        return
    st.markdown(f"**{title}**")
    st.text(citation["quote"])
    st.caption(_location(citation["source_locator"]))
    st.caption(f"Документ · {citation['document_id']}")
    st.caption(f"Версия · {citation['version_id']}")
    st.caption(f"Фрагмент · {citation['chunk_id']}")


def _coverage(report: dict) -> None:
    if report.get("coverage_status") == "partial":
        st.info("Частичный охват. Нормативные требования выделены из выборки RAG.")
    st.write(
        f"Фрагменты цели · {report['reviewed_target_chunks']}"
        f" из {report['total_target_chunks']}"
    )
    if report.get("target_context_limited"):
        st.warning("Выборка цели ограничена числом или длиной фрагментов.")
    if coverage := report.get("coverage"):
        st.write(
            f"Нормативные фрагменты · {coverage['reviewed_requirement_chunks']}, "
            f"усечено · {coverage['clipped_requirement_chunks']}"
        )
        st.caption(
            f"Лимиты · {coverage['target_chunk_limit']} фрагментов цели, "
            f"{coverage['excerpt_character_limit']} символов на выдержку, "
            f"{coverage['extracted_requirement_limit']} извлекаемых требований"
        )
        st.caption(
            f"Поиск RAG · {coverage['requirement_query_count']} запросов, "
            f"до {coverage['requirement_hits_per_query']} результатов на запрос"
        )
        sampled = set(coverage["sampled_requirement_version_ids"])
        for version in report["requirement_version_ids"]:
            label = "В выборке" if version in sampled else "Вне выборки"
            st.text(f"{label} · {version}")
    st.subheader("Расход токенов DeepSeek")
    if usage := report.get("token_usage"):
        measured = usage["calls_with_usage"]
        st.caption(f"Ответы со статистикой · {measured} из {usage['calls']}")
        if measured:
            for column, (key, label) in zip(
                st.columns(3),
                (
                    ("input_tokens", "Входные"),
                    ("output_tokens", "Выходные"),
                    ("total_tokens", "Всего"),
                ),
                strict=True,
            ):
                column.metric(label, usage[key])
            return
    st.caption("Статистика токенов недоступна.")


def show_report(report: dict) -> None:
    """Отобразить report и дать скачать исходный JSON ответа API.

    Показывает статусы, доказательства, предложения и сведения об охвате.
    Для неудачного анализа отображает безопасный код ошибки.
    """
    st.subheader("Отчёт об анализе")
    st.caption("UUID отчёта")
    st.code(report["id"], language=None, wrap_lines=True)
    st.caption(f"Версия цели · {report['version_id']}")
    st.download_button(
        "Скачать отчёт JSON",
        data=json.dumps(report, ensure_ascii=False, indent=2),
        file_name=f"mada-{report['id']}.json",
        mime="application/json",
        on_click="ignore",
        icon=":material/download:",
        key="download_report",
    )
    if report["status"] == "failed":
        code = report.get("error_code")
        st.error(error_message(code))
        if code:
            st.text(f"Код ошибки · {code}")
        _coverage(report)
        return

    requirements = report["requirements"]
    counts = Counter(item["status"] for item in requirements)
    if report.get("coverage_status") == "partial":
        st.info("Анализ частичный. Подробности выборки — во вкладке «Охват и токены».")
    for column, (status, label) in zip(st.columns(3), STATUSES.items(), strict=True):
        column.metric(label, counts[status], border=True)
    st.text(report["conclusion"])

    criteria, findings, details = st.tabs(
        ["Требования", "Несоответствия", "Охват и токены"]
    )
    with criteria:
        for item in requirements:
            label = STATUSES.get(item["status"], "Статус недоступен")
            with st.expander(f"Требование {item['number']} · {label}"):
                _citation("Нормативный источник", item["source"])
                _citation("Доказательство из целевого документа", item.get("evidence"))
                if explanation := item.get("explanation"):
                    st.text(explanation)
                elif item["status"] == "insufficient_evidence":
                    st.caption("В выборке недостаточно проверенных доказательств.")
    with findings:
        if not report["findings"]:
            st.info("В рассмотренной выборке подтверждённых несоответствий нет.")
        for finding in report["findings"]:
            item = finding["requirement"]
            severity = SEVERITIES.get(finding.get("severity"), "не указана")
            with st.expander(f"Требование {item['number']} · Критичность {severity}"):
                _citation("Нормативный источник", item["source"])
                _citation("Цитата из целевого документа", finding.get("evidence"))
                if explanation := finding.get("explanation"):
                    st.markdown("**Обоснование**")
                    st.text(explanation)
                if suggestion := finding.get("suggested_fix"):
                    st.markdown("**Рекомендация**")
                    st.text(suggestion)
    with details:
        _coverage(report)
