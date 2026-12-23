
# MADA - Multi-Agent Document Analyzer

Мультиагентная система интеллектуального анализа документов
с использованием LLM и RAG.

## Статус проекта

В разработке. Backend на FastAPI загружает, хранит, обрабатывает и индексирует документы для семантического поиска. API предназначен только для локальной разработки и не использует авторизацию.

## Технологии

- Python 3.12
- FastAPI
- PostgreSQL 16 и pgvector
- ONNX Runtime CPU и multilingual E5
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

Команда устанавливает зависимости из lock-файла, включая Psycopg 3, python-multipart, pypdf и python-docx.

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
docker compose exec backend python -m backend.migrations
docker compose ps
```

Оба сервиса должны иметь статус `healthy`. Backend доступен на `http://127.0.0.1:8000`. Контейнер запускает Uvicorn от непривилегированного пользователя. Проверка состояния backend использует `/health`, а доступность БД проверяется отдельно через `/health/db`.

В сети Compose backend подключается по адресу `db:5432`. С компьютера разработчика Python и `psql` подключаются к опубликованному адресу `127.0.0.1:5432` по умолчанию. Если внешний порт БД занят, поменяйте `POSTGRES_PORT` в `.env`. Адрес и порт подключения backend внутри Docker останутся `db:5432`.

## Запуск только PostgreSQL и backend через .venv

После локальной установки зависимостей освободите порт `8000`, если backend уже запущен в Docker. Затем запустите PostgreSQL и локальный backend.

```powershell
docker compose stop backend
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m backend.migrations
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

## Подсистема документов

Маршруты FastAPI принимают один файл из поля `file`. Сервис проверяет загрузку, вычисляет SHA-256, извлекает текст и формирует фрагменты. Оригинал сохраняется под случайным ключом, затем репозиторий Psycopg записывает метаданные и фрагменты в одной транзакции.

- `projects` содержит проекты. `documents` связывает документы с проектом.
- `document_versions` хранит неизменяемые версии, имя и формат оригинала, размер, SHA-256, ключ файла и полный извлечённый текст.
- `document_chunks` хранит фрагменты, их порядок и локаторы источников в JSONB. PostgreSQL проверяет уникальность номера и хеша версии внутри документа. При добавлении версии запросы к одному документу сериализуются блокировкой строки.
- Оригиналы хранятся в `.mada-data/`. Docker монтирует ту же папку, которую использует локальный backend. `MADA_DOCUMENT_STORAGE` позволяет выбрать другой каталог. Используйте каталог вне репозитория или под игнорируемой папкой. На Linux каталог должен быть доступен для записи UID/GID `10001:10001`.

Поддерживаются PDF с текстовым слоем, DOCX, TXT и Markdown в UTF-8. PDF разбивается внутри страниц, DOCX — внутри абзацев, включая абзацы ячеек таблиц. Локаторы TXT и Markdown содержат диапазон строк. Номера страниц, абзацев, строк и ячеек начинаются с 1. Символьные позиции начинаются с 0, конец диапазона исключён. `text_start` и `text_end` указывают на диапазон в сохранённом извлечённом тексте. `source_start` и `source_end` относятся к тексту страницы, абзаца или нормализованному текстовому файлу.

Размер файла по умолчанию составляет 20 МиБ. Настройки `MADA_MAX_FILE_BYTES`, `MADA_CHUNK_SIZE` и `MADA_CHUNK_OVERLAP` задаются в `.env`. Начальные параметры chunking — 1000 символов и перекрытие 150. Помимо размера файла ограничены размер multipart-запроса, время его чтения, объём распакованного DOCX, объём извлечённого текста и количество фрагментов.

### Миграции и тестовый проект

Запускайте миграции после старта PostgreSQL и перед первым использованием API документов. SQL-файлы применяются в числовом порядке. Таблица `schema_migrations` фиксирует выполненные миграции, повторный запуск применяет только новые. Команда работает и с уже инициализированным томом.

```powershell
docker compose exec backend python -m backend.migrations --create-project "Локальный проект"
# При локальном запуске backend
.\.venv\Scripts\python.exe -m backend.migrations --create-project "Локальный проект"
```

Флаг `--create-project` создаёт новый проект при каждом вызове и выводит его UUID. Скопируйте его из вывода.

### Запросы к API документов

```powershell
$projectId = Read-Host "UUID проекта"
$base = "http://127.0.0.1:8000/projects/$projectId/documents"
New-Item -ItemType Directory -Force .mada-data | Out-Null
"Первая версия" | Set-Content -Encoding utf8 .mada-data/example.txt
$version = curl.exe -fsS -F "file=@.mada-data/example.txt" $base | ConvertFrom-Json
$document = "$base/$($version.document_id)"
Invoke-RestMethod $base
Invoke-RestMethod $document
"Вторая версия" | Set-Content -Encoding utf8 .mada-data/example.txt
curl.exe -fsS -F "file=@.mada-data/example.txt" "$document/versions"
Invoke-RestMethod "$document/versions"
```

Создание возвращает HTTP 201. При повторной загрузке исходных байтов в проект или байтов уже существующей версии в тот же документ API возвращает HTTP 200 и прежнюю версию. Документ другого проекта возвращает HTTP 404. Ошибки загрузки включают HTTP 413 для превышения размера, HTTP 415 для неподдерживаемого формата и HTTP 422 для файла без извлекаемого содержимого или повреждённого файла.

## Семантический поиск по версиям документов

После запуска Compose примените миграции и создайте проект для проверки.

```powershell
docker compose up -d --build --wait
docker compose exec backend python -m backend.migrations --create-project "Проверка RAG"
Start-Process http://127.0.0.1:8000/docs
```

1. В Swagger выполните `POST /projects/{project_id}/documents` с UUID проекта и TXT-файлом, например с текстом «Северное сияние возникает при взаимодействии солнечного ветра с атмосферой Земли». Скопируйте `id` из ответа загрузки как `version_id`.
2. Выполните `POST /projects/{project_id}/rag/versions/{version_id}/index`. Ответ содержит `document_id`, `version_id`, `model_id` и `indexed_chunks`. Вызов можно повторить.
3. Выполните `POST /projects/{project_id}/rag/search` с тем же `project_id` и явным списком нужных версий.

```json
{
  "query": "Как образуется полярное сияние?",
  "version_ids": ["00000000-0000-0000-0000-000000000000"],
  "limit": 5
}
```

Замените UUID в примере на `id` загруженной версии. В `hits` возвращаются `document_id`, `version_id`, `chunk_id`, `content`, `source_locator` и косинусное сходство `similarity` от −1 до 1. Повторяющиеся UUID обрабатываются один раз. Список версий обязателен и принимает до 100 UUID. Параметр `limit` принимает от 1 до 50 и по умолчанию равен 10. Для отсечения совпадений можно передать `min_similarity` от −1 до 1. Подходящий порог зависит от набора документов.

Если прохождение порога даёт ноль совпадений, `hits` пуст. Версии с отсутствующими или неполными векторами перечисляются в `unindexed_version_ids` и исключаются из выдачи целиком. Если готовы хотя бы некоторые версии, они участвуют в поиске. Неизвестная версия или версия другого проекта возвращает `404` для всего запроса. Пустой запрос и запрос, превышающий лимит модели при поиске по готовым версиям, возвращают `422`. `409` при индексации означает, что исходные фрагменты версии отсутствуют. `503` означает недоступность модели или базы. После восстановления повторите запрос.

Модель [`intfloat/multilingual-e5-small`](https://huggingface.co/intfloat/multilingual-e5-small) запускается через ONNX Runtime на CPU. Ревизия весов и способ агрегации входят в `model_id`. Файлы токенизатора и ONNX размером около 490 МБ загружаются при первой индексации или при первом поиске по готовым версиям. Compose сохраняет файлы в именованном томе `model_cache`. Локальный Python использует `.mada-models/` или путь из `MADA_MODEL_CACHE`. Для работы из заполненного кеша установите `HF_HUB_OFFLINE=1` в `.env` для Compose и пересоздайте backend командой `docker compose up -d --wait`. Для локального Python установите `$env:HF_HUB_OFFLINE = "1"` перед запуском. Загрузка файлов модели не передаёт сервису Hugging Face тексты документов и запросов.

Модель получает префиксы `query:` и `passage:`. Фрагменты, которые не помещаются в 512 токенов вместе с префиксом и служебными токенами, обрабатываются окнами. Векторы окон усредняются с весом по числу токенов, затем результат нормализуется. Все токены учитываются, хотя усреднение может ослабить совпадение с короткой темой внутри длинного фрагмента. PostgreSQL хранит по одному вектору из 384 компонент на пару «фрагмент, модель». Повторная индексация заменяет векторы версии одной транзакцией. Содержимое фрагментов, версии и их локаторы сохраняются в существующих таблицах.

`backend.rag.service.RagService.search(project_id, request)` доступен будущим агентам напрямую. Вызывающая сторона должна определить допустимые версии до вызова. SQL ограничивает область поиска переданным проектом и выбранными версиями. Проверка прав пользователя пока отсутствует. `content` содержит недоверенный текст документа и предназначен для передачи как данные источника. Индексация синхронна, а ранжирование выполняет точный поиск pgvector в выбранной области без приближённого индекса.

Для ручной проверки сохранности данных выполните `docker compose restart db backend`, дождитесь готовности сервисов и повторите тот же запрос поиска в Swagger. Результаты и локаторы должны сохраниться без повторной индексации. `docker compose stop` и повторный `up` также сохраняют именованные тома.

## Проверка проекта

Обычный запуск pytest не требует базы данных и не загружает модель. В CI интеграционные тесты дополнительно используют PostgreSQL с pgvector и подменяемый embedding-провайдер.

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

Интеграционные тесты подключаются к реальной БД. Они проверяют pgvector, миграции, версии документов, локаторы, изоляцию поиска, неполные индексы, конкурентные повторы и откат при ошибках. Тесты создают отдельную временную схему со случайным именем и собственный каталог оригиналов. Если БД недоступна, тесты завершаются ошибкой.

Отдельная проверка настоящей модели на небольшом наборе русскоязычных документов и запросов запускается явно.

```powershell
$env:MADA_RUN_MODEL_TESTS = "1"
python -m pytest -v tests/test_rag_real_model.py
Remove-Item Env:MADA_RUN_MODEL_TESTS
```

## Структура проекта

- `backend/main.py` — приложение FastAPI и маршруты проверки состояния.
- `backend/database.py` — конфигурация подключения и проверка PostgreSQL и pgvector.
- `backend/documents/router.py` и `schemas.py` — загрузка, маршруты и схемы ответов.
- `backend/documents/service.py` и `repository.py` — обработка загрузки и операции PostgreSQL.
- `backend/documents/extractors.py`, `chunking.py` и `storage.py` — извлечение текста, локаторы, фрагменты и файловое хранилище.
- `backend/documents/config.py` и `exceptions.py` — параметры обработки и ошибки API.
- `backend/rag/e5.py` и `embeddings.py` — локальный ONNX-провайдер и контракт embeddings.
- `backend/rag/service.py`, `repository.py`, `router.py` и `schemas.py` — индексация и поиск, SQL-операции и API.
- `backend/migrations/` — SQL-миграции и команда их применения.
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

Обработка синхронна. Парсинг ограничен 15 секундами и двумя параллельными процессами на экземпляр backend. В Linux процессы дополнительно ограничены по памяти и CPU. При локальном запуске на Windows действуют лимиты содержимого и времени, жёсткого лимита памяти процесса нет.

Сканы без текстового слоя и зашифрованные файлы отклоняются. DOCX обрабатывает текст основного тела документа, включая ячейки таблиц. Изображения, колонтитулы и сноски не извлекаются. API не предоставляет скачивание и удаление файлов. При аварии между сохранением оригинала и подтверждением транзакции может остаться файл без записи в БД. Анализ с помощью LLM относится к следующим этапам.
