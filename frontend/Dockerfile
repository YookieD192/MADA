FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    HOME=/home/mada

WORKDIR /app

RUN --mount=type=bind,source=requirements.lock.txt,target=/tmp/requirements.lock.txt \
    python -m pip install --no-cache-dir --constraint /tmp/requirements.lock.txt \
        streamlit httpx

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin mada
COPY frontend/ ./frontend/
COPY .streamlit/config.toml ./.streamlit/config.toml

USER mada
EXPOSE 8501

CMD ["python", "-m", "streamlit", "run", "frontend/app.py", "--server.address=0.0.0.0", "--server.headless=true"]
