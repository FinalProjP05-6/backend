# syntax=docker/dockerfile:1
# Two images from one file (compose picks them with `target`):
#   api            : default dependencies only. No document-ai, no Paddle, no GitHub access needed.
#   extract-worker : + `extract` group (document-ai, Paddle) and the OCR models. linux/amd64 only,
#                    because paddlepaddle 3.3.1 has no linux aarch64 wheel.

FROM python:3.11-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH="/opt/venv/bin:$PATH"
COPY pyproject.toml uv.lock .python-version ./


FROM base AS extract-build
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
# document-ai is a private repo. Rather than a GitHub token, git fetches the commit pinned in
# uv.lock from a local clone passed as the build context "document-ai" (compose additional_contexts).
# uv still checks out exactly the locked commit, and nothing about the clone ends up in an image
# layer: the bind mount and the GIT_CONFIG_* variables exist only during this RUN.
RUN --mount=type=bind,from=document-ai,target=/document-ai \
    --mount=type=cache,target=/root/.cache/uv \
    GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0=url.file:///document-ai.insteadOf \
    GIT_CONFIG_VALUE_0=https://github.com/FinalProjP05-6/document-ai \
    GIT_CONFIG_KEY_1=safe.directory GIT_CONFIG_VALUE_1='*' \
    GIT_TERMINAL_PROMPT=0 \
    uv sync --frozen --no-dev --group extract
# Models are fetched at build time only (document-ai never downloads at run time).
RUN python -m document_ai.download_models --output /opt/models


FROM python:3.11-slim AS extract-worker
# libgomp1: Paddle. libgl1, libglib2.0-0: OpenCV (pulled in by paddleocr / preprocess).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=extract-build /opt/venv /opt/venv
COPY --from=extract-build /opt/models /opt/models
WORKDIR /srv
ENV PATH="/opt/venv/bin:$PATH" \
    EXTRACTOR=document_ai \
    DOCUMENT_AI_MODEL_DIR=/opt/models \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
CMD ["python", "-m", "app.worker.extract"]


# Last stage = default target, so a plain `docker build .` gives the api image.
FROM base AS api
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
