
# MADA - Multi-Agent Document Analyzer

Мультиагентная система интеллектуального анализа документов
с использованием LLM и RAG.

## Статус проекта

В разработке. Backend на FastAPI предоставляет документацию API и проверки состояния приложения, PostgreSQL и pgvector.

## Технологии

- Python 3.12
- FastAPI
- PostgreSQL 16 и pgvector
- Docker Compose
- Streamlit
- pytest
- Ruff

## Локальная установка (Windows, PowerShell)

```powershell
git clone https://github.com/YookieD192/MADA.git
cd MADA
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]" -c requirements.lock.txt
```

Команда установки добавляет Psycopg 3 с бинарным пакетом и python-dotenv в существующую `.venv`.

## Настройка окружения

Запустите Docker Desktop в режиме Linux-контейнеров. В корне проекта создайте локальный файл конфигурации.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Замените заполнитель `POSTGRES_PASSWORD` в `.env` своим локальным паролем. Для общего файла Compose и Python подойдёт случайный пароль из букв и цифр. Уже установленные переменные окружения имеют приоритет над `.env`. Файл `.env` исключён из Git.

## Запуск backend и PostgreSQL в Docker

```powershell
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
```

Оба сервиса должны иметь статус `healthy`. Backend доступен на `http://127.0.0.1:8000`. Контейнер запускает Uvicorn от непривилегированного пользователя. Проверка состояния backend использует `/health`, а доступность БД проверяется отдельно через `/health/db`.

В сети Compose backend подключается по адресу `db:5432`. С компьютера разработчика Python и `psql` подключаются к опубликованному адресу `127.0.0.1:5432` по умолчанию. Если внешний порт БД занят, поменяйте `POSTGRES_PORT` в `.env`. Адрес и порт подключения backend внутри Docker останутся `db:5432`.

## Запуск только PostgreSQL и backend через .venv

После локальной установки зависимостей освободите порт `8000`, если backend уже запущен в Docker. Затем запустите PostgreSQL и локальный backend.

```powershell
docker compose stop backend
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload
```

## Проверка API

| Маршрут | Назначение |
| --- | --- |
| `GET /health` | Проверка состояния. Возвращает HTTP 200 и `{"status": "ok"}`. |
| `GET /health/db` | Возвращает HTTP 200 и `{"status": "ok"}`, если PostgreSQL отвечает и расширение `vector` включено. В остальных случаях возвращает HTTP 503 и `{"status": "unavailable"}`. |
| `GET /docs` | Интерактивная документация Swagger UI. |
| `GET /redoc` | Документация ReDoc. |
| `GET /openapi.json` | Схема OpenAPI в JSON. |

Проверьте оба маршрута из второго окна PowerShell. При остановленном PostgreSQL `/health` по-прежнему возвращает HTTP 200, а `/health/db` возвращает HTTP 503.

```powershell
curl.exe -i http://127.0.0.1:8000/health
curl.exe -i http://127.0.0.1:8000/health/db
curl.exe -i http://127.0.0.1:8000/docs
```

Для проверки отказа БД выполните `docker compose stop db` и повторите запросы к `/health` и `/health/db`. Восстановите БД командой `docker compose up -d --wait db`. После восстановления оба маршрута должны вернуть HTTP 200.

## Остановка и данные PostgreSQL

Остановите локальный Uvicorn через `Ctrl+C`, если он запущен. Для остановки контейнеров используйте `docker compose stop`. Для повторного запуска обоих сервисов выполните `docker compose up -d --wait`. Для запуска только PostgreSQL укажите сервис `db`.

Именованный том `postgres_data` сохраняет данные между запусками. При первой инициализации пустого тома PostgreSQL выполняет `001_enable_pgvector.sql` и включает расширение `vector` в заданной базе.

```powershell
docker compose exec db psql -U mada -d mada -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
```

Если поменяли `POSTGRES_USER` или `POSTGRES_DB`, подставьте их значения вместо `mada` в команде `psql`. Если том был инициализирован раньше и расширения в нём нет, выполните SQL-файл с действующими учётными данными и именем базы.

```powershell
docker compose exec db psql -U mada -d mada -v ON_ERROR_STOP=1 -f /docker-entrypoint-initdb.d/001_enable_pgvector.sql
```

Параметры `POSTGRES_DB`, `POSTGRES_USER` и `POSTGRES_PASSWORD` задают начальную конфигурацию. Изменение этих переменных после инициализации тома не обновляет существующую базу или роль.

## Проверка проекта

Обычный запуск pytest не требует базы данных.

```powershell
python -m pip check
python -m pytest -v
python -m ruff check .
python -m ruff format --check .
```

Для интеграционных тестов запустите PostgreSQL через Docker Compose и разрешите запуск тестов явно.

```powershell
$env:MADA_RUN_DB_TESTS = "1"
python -m pytest -v -m integration
Remove-Item Env:MADA_RUN_DB_TESTS
```

Интеграционные тесты подключаются к реальной БД и проверяют запрос `SELECT 1`, наличие `vector` и ближайший вектор во временной таблице. Если БД недоступна, тесты завершаются ошибкой.

## Структура проекта

- `backend/main.py` — приложение FastAPI и маршруты проверки состояния.
- `backend/database.py` — конфигурация подключения и проверка PostgreSQL и pgvector.
- `compose.yaml` — сервисы backend и PostgreSQL и том данных.
- `Dockerfile` — образ backend с зафиксированными runtime-зависимостями.
- `.dockerignore` — список файлов, доступных при сборке образа.
- `docker/postgres/init/001_enable_pgvector.sql` — включение расширения `vector`.
- `.env.example` — шаблон локальной конфигурации.
- `frontend/` — пакет для будущего пользовательского интерфейса.
- `tests/` — модульные и интеграционные тесты, тесты маршрутов и smoke-тест импортов.
- `.github/workflows/ci.yml` — автоматические проверки в GitHub Actions.
- `pyproject.toml` — метаданные, зависимости и настройки инструментов.
- `requirements.lock.txt` — зафиксированные версии зависимостей.

## Ограничения и развитие схемы

Конфигурация Docker Compose предназначена для локальной разработки на одном компьютере. Для публичного развёртывания потребуется отдельная настройка доступа и управления секретами. Backend открывает короткое синхронное подключение при запросе `/health/db`.

На следующем этапе предстоит связать проекты с документами, версии с документами, а фрагменты с конкретными версиями. Схема будет хранить локаторы источников для фрагментов, результаты анализа и историю версий. Размерность эмбеддингов будет определена после выбора модели. Предметные таблицы и миграции на текущем этапе отсутствуют.
