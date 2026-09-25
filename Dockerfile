# Arbiter: one small image, one process, SQLite in a volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ src/
COPY data/ data/
COPY tools/ tools/
COPY alembic.ini .dogfood.toml ./

RUN useradd --create-home --uid 10001 arbiter && mkdir -p /data && chown arbiter /data
USER arbiter

ENV PYTHONPATH=/app/src \
    ARBITER_DATA_DIR=/data \
    ARBITER_FIXTURES=/app/data/fixtures.json \
    ARBITER_PORT=8080

EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).status == 200 else 1)"

# Migrates the schema, seeds fixtures on first boot, prints test logins, serves.
CMD ["python", "-m", "arbiter"]
