FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MISE_DATABASE_URL=sqlite:////data/mise.db

COPY pyproject.toml README.md ./
COPY mise ./mise

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && mkdir -p /data

EXPOSE 8000

CMD ["sh", "-c", "uvicorn mise.api.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
