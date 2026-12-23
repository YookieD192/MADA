FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MADA_MODEL_CACHE=/app/model-cache

WORKDIR /app

RUN --mount=type=bind,source=requirements.lock.txt,target=/tmp/requirements.lock.txt \
    python -m pip install --no-cache-dir --constraint /tmp/requirements.lock.txt \
        fastapi "psycopg[binary]" pypdf python-docx python-dotenv python-multipart uvicorn \
        huggingface-hub numpy onnxruntime tokenizers httpx

RUN groupadd --gid 10001 mada \
    && useradd --uid 10001 --gid mada --no-create-home --shell /usr/sbin/nologin mada \
    && install -d -o mada -g mada /app/model-cache

COPY backend/ ./backend/

ENV HF_HOME=/app/model-cache
USER 10001:10001
EXPOSE 8000

CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
