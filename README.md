
# MADA - Multi-Agent Document Analyzer

Мультиагентная система интеллектуального анализа документов
с использованием LLM и RAG.

## Статус проекта

В разработке. Backend на FastAPI предоставляет проверку состояния и документацию API.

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

## Запуск backend

В корне проекта выполните:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload
```

По умолчанию сервер доступен на `http://127.0.0.1:8000`.

| Маршрут | Назначение |
| --- | --- |
| `GET /health` | Проверка состояния. Возвращает HTTP 200 и `{"status": "ok"}`. |
| `GET /docs` | Интерактивная документация Swagger UI. |
| `GET /redoc` | Документация ReDoc. |
| `GET /openapi.json` | Схема OpenAPI в JSON. |

## Проверка проекта

```powershell
python -m pip check
python -m pytest -v
python -m ruff check .
python -m ruff format --check .
```

## Структура проекта

- `backend/main.py` — приложение FastAPI и маршрут `/health`.
- `frontend/` — пакет для будущего пользовательского интерфейса.
- `tests/` — тесты маршрутов и smoke-тест импортов.
- `.github/workflows/ci.yml` — автоматические проверки в GitHub Actions.
- `pyproject.toml` — метаданные, зависимости и настройки инструментов.
- `requirements.lock.txt` — зафиксированные версии зависимостей.
