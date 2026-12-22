
# MADA - Multi-Agent Document Analyzer

Мультиагентная система интеллектуального анализа документов
с использованием LLM и RAG.

## Статус проекта

В разработке. Подготовлено базовое Python-окружение.

## Технологии

- Python 3.12
- FastAPI
- Streamlit
- pytest
- Ruff

## Локальная установка (Windows, PowerShell)

```powershell
git clone https://github.com/YookieD192/MADA.git
cd MADA
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]" -c requirements.lock.txt
```

## Проверка проекта

```powershell
python -m pytest -v
python -m ruff check .
python -m ruff format --check .
```

## Структура проекта

- backend/ — серверная часть.
- frontend/ — пользовательский интерфейс.
- tests/ — автоматические тесты.
- docs/ — документация проекта.
