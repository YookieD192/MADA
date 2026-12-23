"""Сформировать локальную HTML-справку MADA стандартным pydoc."""

import re
import sys
from html import escape
from importlib import import_module
from pathlib import Path
from pydoc import HTMLDoc, getdoc

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "_build" / "pydoc"
GROUPS = {
    "API, PostgreSQL и миграции": (
        "backend",
        "backend.main",
        "backend.database",
        "backend.migrations",
        "backend.migrations.__main__",
    ),
    "Работа с документами": (
        "backend.documents",
        "backend.documents.config",
        "backend.documents.router",
        "backend.documents.schemas",
        "backend.documents.service",
        "backend.documents.extractors",
        "backend.documents.chunking",
        "backend.documents.storage",
        "backend.documents.repository",
        "backend.documents.exceptions",
    ),
    "Индексация и поиск": (
        "backend.rag",
        "backend.rag.router",
        "backend.rag.schemas",
        "backend.rag.service",
        "backend.rag.embeddings",
        "backend.rag.e5",
        "backend.rag.repository",
        "backend.rag.exceptions",
    ),
    "Агенты и анализ": (
        "backend.analysis",
        "backend.analysis.router",
        "backend.analysis.schemas",
        "backend.analysis.agents",
        "backend.analysis.orchestrator",
        "backend.analysis.llm",
        "backend.analysis.repository",
        "backend.analysis.errors",
    ),
    "Интерфейс Streamlit": (
        "frontend",
        "frontend.app",
        "frontend.api",
        "frontend.report",
    ),
}
ANCHOR = re.compile(r'<a href="([^"]+)"([^>]*)>(.*?)</a>', re.DOTALL)


class ReferenceHTML(HTMLDoc):
    """Форматтер pydoc с относительными именами исходников."""

    def filelink(self, url: str, path: str) -> str:
        """Показать путь path относительно корня репозитория."""
        return f"<code>{escape(Path(path).relative_to(ROOT).as_posix())}</code>"


def _link(match: re.Match[str], pages: set[str]) -> str:
    """Нормализовать ссылку pydoc и оставить текст для внешних модулей Python."""
    href, attrs, label = match.groups()
    if href == ".":
        return '<a href="index.html">К оглавлению</a>'
    path = href.partition("#")[0]
    if re.fullmatch(r"[\w.]+\.html", path) and path not in pages:
        return label
    return f'<a href="{href}"{attrs}>{label}</a>'


def _page(title: str, content: str) -> str:
    """Оформить страницу UTF-8 без внешних ресурсов."""
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · MADA</title>
<style>
body {{ max-width: 76rem; margin: 2rem auto; padding: 0 1rem;
       color: #172620; background: #f8faf8; font: 1rem/1.5 system-ui, sans-serif; }}
a {{ color: #145949; }}
.heading, .section {{ width: 100%; }}
.title, .bigsection {{ font-size: 1.25rem; }}
.extra {{ text-align: right; }}
.heading, .section-title {{ background: #e4efe8; padding: .5rem; }}
td {{ vertical-align: top; }}
li {{ margin: .25rem 0; }}
code, .code {{ font-family: ui-monospace, monospace; overflow-wrap: anywhere; }}
</style>
</head>
<body>
<main>
{content}
</main>
</body>
</html>
"""


def main() -> None:
    """Импортировать перечисленные модули и записать их страницы и оглавление."""
    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    modules = {name: import_module(name) for names in GROUPS.values() for name in names}
    pages = {f"{name}.html" for name in modules}
    formatter = ReferenceHTML()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, module in modules.items():
        html = ANCHOR.sub(
            lambda match: _link(match, pages), formatter.docmodule(module)
        )
        (OUTPUT / f"{name}.html").write_text(_page(name, html), encoding="utf-8")

    sections = ["<h1>Справка по исходному коду MADA</h1>"]
    for label, names in GROUPS.items():
        sections.append(f"<h2>{escape(label)}</h2><ul>")
        for name in names:
            summary = getdoc(modules[name]).splitlines()[0]
            sections.append(
                f'<li><a href="{name}.html"><code>{name}</code></a>'
                f" · {escape(summary)}</li>"
            )
        sections.append("</ul>")
    index = OUTPUT / "index.html"
    index.write_text(_page("Оглавление", "\n".join(sections)), encoding="utf-8")
    print(f"Модулей: {len(modules)}. Оглавление: {index.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
