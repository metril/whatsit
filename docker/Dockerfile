# syntax=docker/dockerfile:1
# Build from the repo root:
#   docker build -f docker/Dockerfile --build-arg VERSION=0.1.0 -t whatsit:local .
# Base images are pinned by digest (multi-platform index digests).

# The built site is the same on every platform, so it is built on the build platform only.
FROM --platform=$BUILDPLATFORM node:24-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS frontend
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# uv only builds the venv; it is not copied into the final image.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS backend
COPY --from=ghcr.io/astral-sh/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82 /uv /usr/local/bin/uv
# The venv lives at the same path in both stages because its scripts hold absolute paths.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /src
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
# Not editable: the package is copied into the venv, so the source tree is not needed at run time.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
# Python writes nothing next to the code, so the root filesystem can be read-only.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH

RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data /photos /cache \
    && chown app:app /data /photos /cache

COPY --from=backend /opt/venv /opt/venv
COPY --from=frontend /fe/dist /app/static
COPY LICENSE /app/LICENSE
ARG VERSION=
ARG REVISION=
LABEL org.opencontainers.image.title="whatsit" \
      org.opencontainers.image.version="${VERSION:-dev}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/metril/whatsit" \
      org.opencontainers.image.licenses="LicenseRef-Proprietary"

# The app reads its version from this file; "dev" when no VERSION build argument is given.
RUN if [ -n "$VERSION" ]; then printf '%s\n' "$VERSION" > /app/VERSION; fi

USER app
WORKDIR /data
# Only /data is a declared volume, so a forgotten /photos or /cache mount never becomes a silent
# anonymous volume: without them, whatsit keeps photos and pictures under /data.
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]

CMD ["whatsit", "serve"]
