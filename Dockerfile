# syntax=docker/dockerfile:1
# Three images from one file (compose picks them with `target`):
#   api            : default dependencies only. No document-ai, no Paddle, no GitHub access needed.
#   extract-worker : + `extract` group (document-ai, Paddle) and the OCR models. linux/amd64 only,
#                    because paddlepaddle 3.3.1 has no linux aarch64 wheel.
#   review-worker  : default dependencies + the compiled Rule Engine policy. Pure Python, no
#                    architecture-specific code; the build platform is chosen by the caller (CI).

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


FROM base AS review-build
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
# Fetch both locked SDK commits from local clones. Document AI has no OCR extras here.
RUN --mount=type=bind,from=decision-ai,target=/decision-ai \
    --mount=type=bind,from=document-ai,target=/document-ai \
    --mount=type=cache,target=/root/.cache/uv \
    GIT_CONFIG_COUNT=3 \
    GIT_CONFIG_KEY_0=url.file:///decision-ai.insteadOf \
    GIT_CONFIG_VALUE_0=https://github.com/FinalProjP05-6/decision-ai \
    GIT_CONFIG_KEY_1=url.file:///document-ai.insteadOf \
    GIT_CONFIG_VALUE_1=https://github.com/FinalProjP05-6/document-ai \
    GIT_CONFIG_KEY_2=safe.directory GIT_CONFIG_VALUE_2='*' \
    GIT_TERMINAL_PROMPT=0 \
    uv sync --frozen --no-dev --group review
COPY scripts/check_review_dependencies.py ./scripts/check_review_dependencies.py
RUN python scripts/check_review_dependencies.py

# Keyless/private-source-free target for CI. Real deployment uses review-worker below.
FROM base AS review-worker-mock
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY app ./app
COPY policies ./policies
# The integration example policy (TUITION-INTEGRATION-v2-draft), compiled at build time with the
# same command as docs/rule-engine/execution.md. --require-executable: a policy that cannot run fails
# the build. It is an integration example, not the company policy, so it goes to examples/ and not
# to an operational runtime directory. The worker reads it only via REVIEW_POLICY_PATH (compose).
# DATABASE_URL is a placeholder: app.config needs one at import, nothing connects during the build.
RUN mkdir -p /srv/review-policies/examples \
    && DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/tuition_integration_authoring.yaml \
        --bindings policies/examples/tuition_integration_bindings.yaml \
        --runtime-output /srv/review-policies/examples/tuition_integration.json --require-executable
RUN DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/tuition_automatic_authoring.yaml \
        --bindings policies/examples/tuition_automatic_bindings.yaml \
        --runtime-output /srv/review-policies/examples/tuition_automatic.json --require-executable
# v2 (#92): 문서 종류·학교·학기를 규칙으로 대조한다. 배포에서 REVIEW_POLICY_PATH로 선택한다.
RUN DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/tuition_automatic_v2_authoring.yaml \
        --bindings policies/examples/tuition_automatic_v2_bindings.yaml \
        --runtime-output /srv/review-policies/examples/tuition_automatic_v2.json --require-executable
# v3: J6 장학금 검산 정책. 실행 시 REVIEW_POLICY_PATH로 선택한다.
RUN DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/tuition_automatic_v3_authoring.yaml \
        --bindings policies/examples/tuition_automatic_v3_bindings.yaml \
        --runtime-output /srv/review-policies/examples/tuition_automatic_v3.json --require-executable
RUN python -m app.worker.compile_tuition_jev_policy --examples policies/examples \
        --output /srv/review-policies/examples/tuition_automatic_jev.json
# #127: 자동차등록증 인정 기준(프로젝트 설계 VH-D01~D08, 사규 미확인). REVIEW_EXTRA_POLICY_PATHS로 올린다.
RUN DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/vehicle_registration_v1_authoring.yaml \
        --bindings policies/examples/vehicle_registration_v1_bindings.yaml \
        --runtime-output /srv/review-policies/examples/vehicle_registration_v1.json --require-executable
# #153: 의료비 확인 기준(프로젝트 설계 MED-D01~D06, 사규 미확인). REVIEW_EXTRA_POLICY_PATHS로 올린다.
RUN DATABASE_URL=postgresql+psycopg://build@localhost/build python -m app.rule_engine.policy_review \
        policies/examples/medical_receipt_v1_authoring.yaml \
        --bindings policies/examples/medical_receipt_v1_bindings.yaml \
        --runtime-output /srv/review-policies/examples/medical_receipt_v1.json --require-executable
CMD ["python", "-m", "app.worker.review"]


# Runtime image includes the pinned Decision AI package; default DECISION_CLIENT stays mock.
FROM review-worker-mock AS review-worker
COPY --from=review-build /opt/venv /opt/venv
COPY scripts/check_review_dependencies.py ./scripts/check_review_dependencies.py

# Last stage = default target, so a plain `docker build .` gives the api image.
FROM base AS api
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
# #120: 규정 편집 API가 DB에 게시본이 없을 때 시작점으로 보여 줄 authoring·bindings 원본.
# 배포가 POLICY_AUTHORING_PATH / POLICY_BINDINGS_PATH로 고른다(워커의 REVIEW_POLICY_PATH와 같은 버전).
COPY policies ./policies
