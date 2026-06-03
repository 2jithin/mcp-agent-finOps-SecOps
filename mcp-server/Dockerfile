# syntax=docker/dockerfile:1.7

# Stage 1 — build a tight virtualenv from pyproject.toml
FROM python:3.12-slim AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml ./
COPY app ./app
# A plain pip venv install. We deliberately don't pull in `uv` here — the
# default /bin/sh in python:3.12-slim is dash, which can't run uv's preferred
# `<(uv pip compile ...)` process-substitution one-liner. pip is slower by
# ~30s per build but works everywhere.
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir .

# Stage 2 — runtime image, no build toolchain
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8080

# Non-root user — workload identity sidecar works fine without root,
# and AKS Automatic enforces non-root containers.
RUN groupadd --system --gid 1001 app && \
    useradd  --system --uid 1001 --gid app --create-home --shell /bin/bash app

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app app ./app

USER app
EXPOSE 8080

# Healthcheck for Docker users running locally; K8s uses its own probes.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request, os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/health').read()" || exit 1

# Access logs ON — they're the only way to see *what* path Open WebUI's tool
# server dispatcher actually hit when a tool call fails (FastAPI's stock 404
# body `{"detail":"Not Found"}` is otherwise indistinguishable from a
# hallucinated reply). Volume is tiny (one line per request, single-replica,
# read-only API) so cost is negligible.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1"]
