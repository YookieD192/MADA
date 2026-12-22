FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN --mount=type=bind,source=requirements.lock.txt,target=/tmp/requirements.lock.txt \
    python -m pip install --no-cache-dir --constraint /tmp/requirements.lock.txt \
        fastapi "psycopg[binary]" pypdf python-docx python-dotenv python-multipart uvicorn

RUN groupadd --gid 10001 mada \
    && useradd --uid 10001 --gid mada --no-create-home --shell /usr/sbin/nologin mada

COPY backend/ ./backend/

USER 10001:10001
EXPOSE 8000

CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
