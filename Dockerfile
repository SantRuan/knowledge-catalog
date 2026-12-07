FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install -e ".[dev]"

COPY alembic.ini ./
COPY alembic ./alembic
COPY fixtures ./fixtures
COPY scripts ./scripts
COPY tests ./tests

EXPOSE 8080
# Cloud Run injeta $PORT. O mesmo image serve api, indexer (push) e worker (pull).
CMD ["sh", "-c", "uvicorn kc.api.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
