FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV_FILE=""

WORKDIR /srv

COPY pyproject.toml README.md alembic.ini ./
COPY app ./app
COPY ingestion ./ingestion
COPY migrations ./migrations
COPY config ./config
COPY scripts/start_render.sh ./scripts/start_render.sh

RUN pip install ".[api,ingestion,ui]"

RUN useradd --create-home --uid 1000 appuser && mkdir -p /srv/data && chown appuser /srv/data
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
