# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

RUN uv sync --frozen --no-dev --extra api

FROM python:3.12-slim AS runtime

RUN groupadd --system docpipe && useradd --system --gid docpipe --create-home docpipe

WORKDIR /app
COPY --from=builder --chown=docpipe:docpipe /app/.venv /app/.venv
COPY --chown=docpipe:docpipe config/ ./config/
COPY --chown=docpipe:docpipe docs/schemas/ ./docs/schemas/
COPY --chown=docpipe:docpipe datasets/ ./datasets/

ENV PATH="/app/.venv/bin:$PATH" \
    DOCPIPE_LOG_REDACT=true \
    DOCPIPE_BILLING_MODE=free_tier \
    DOCPIPE_MAX_MONTHLY_USD=0.00

USER docpipe
EXPOSE 8000

CMD ["uvicorn", "docpipe.api.app:create_app", "--factory", "--host", "127.0.0.1", "--port", "8000"]
