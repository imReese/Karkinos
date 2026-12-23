# ---- Stage 1: Build React frontend ----
FROM node:24.24.0-alpine3.24@sha256:0a86784c21bbebb1d901d01fcfb06659da580c0d7e81a712d93e4fa2fb3a89f0 AS frontend-build
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src/ ./src/
COPY web/test-fixtures/shadow-observations.ts web/test-fixtures/publication-policy.ts web/test-fixtures/research-simulation-fixture.ts ./test-fixtures/
RUN npm run build

# ---- Stage 2: Python runtime ----
FROM python:3.12.15-slim-trixie@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704

ARG UV_VERSION=0.11.28
ARG VERSION=dev

LABEL org.opencontainers.image.version="${VERSION}" \
    org.opencontainers.image.source="https://github.com/imReese/Karkinos" \
    org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:${PATH} \
    KARKINOS_WORKSPACE=/app \
    KARKINOS_CONFIG_PATH=/app/config.json \
    KARKINOS_DATA_DIR=/app/data/store \
    KARKINOS_HOST=0.0.0.0 \
    KARKINOS_PORT=8000

WORKDIR /app

RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# Keep the runtime image limited to locked packaging metadata and production
# Python packages. README and LICENSE are required by the package build;
# private configuration and local runtime evidence are never build inputs.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY account_truth/ ./account_truth/
COPY analytics/ ./analytics/
COPY backtest/ ./backtest/
COPY core/ ./core/
COPY data/ ./data/
COPY domain/ ./domain/
COPY execution/ ./execution/
COPY notification/ ./notification/
COPY risk/ ./risk/
COPY server/ ./server/
COPY strategy/ ./strategy/
COPY --from=frontend-build /app/web/dist /app/web/dist

RUN uv sync --locked --extra server --no-dev && \
    useradd --create-home --shell /bin/bash karkinos && \
    mkdir -p /app/data/store && \
    chown -R karkinos:karkinos /app

USER karkinos

VOLUME ["/app/data/store"]

EXPOSE 8000

CMD ["python", "-m", "server"]
