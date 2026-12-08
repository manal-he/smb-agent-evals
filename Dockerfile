# syntax=docker/dockerfile:1.7
# Multi-stage: build a venv, then copy it into a slim non-root runtime.

FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# Optional provider SDKs baked into the image: gemini (Gemini API / Vertex AI, used by the Cloud Run
# config) by default; build with --build-arg EXTRAS=providers for all of them (openai covers Mistral).
# uv resolves the optional extras quickly where pip's backtracking can take many minutes.
ARG EXTRAS=gemini
RUN pip install "uv>=0.5" && python -m venv /opt/venv && uv pip install --python /opt/venv/bin/python ".[${EXTRAS}]"

FROM python:3.11-slim AS runtime
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown 10001 /data
COPY --from=builder /opt/venv /opt/venv
COPY evals /app/evals
WORKDIR /app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SMB_DATA_DIR=/data \
    SMB_ENV=prod \
    PORT=8080
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')" || exit 1
# Cloud Run injects PORT; exec so uvicorn receives SIGTERM directly.
CMD ["sh", "-c", "exec uvicorn smb_agent.api.app:create_app --factory --host 0.0.0.0 --port ${PORT}"]
