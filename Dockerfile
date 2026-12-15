# syntax=docker/dockerfile:1.7
#
# Multi-stage build:
#   builder  - Rust + uv compile the native extension and install the app into /app/.venv
#   runtime  - slim Python with only the virtualenv; runs as an unprivileged user
#
# One image serves every role: `serve` (API), `worker`, `db upgrade`, the CLI and the MCP server.

ARG PYTHON_VERSION=3.12
ARG DEBIAN_RELEASE=trixie

FROM rust:1-slim-${DEBIAN_RELEASE} AS rust

FROM python:${PYTHON_VERSION}-slim-${DEBIAN_RELEASE} AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH=/usr/local/cargo/bin:$PATH \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src

# Dependencies first: this layer is reused until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# The project itself, built in release mode as a regular (non-editable) wheel.
COPY Cargo.toml Cargo.lock README.md LICENSE ./
COPY crates ./crates
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/src/target \
    uv sync --frozen --no-dev --no-editable \
    && /app/.venv/bin/python -c "import precedent._core"


FROM python:${PYTHON_VERSION}-slim-${DEBIAN_RELEASE} AS runtime
ARG VERSION=0.0.0-dev
LABEL org.opencontainers.image.title="precedent" \
      org.opencontainers.image.description="Incident memory for on-call engineers and AI agents" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/PRAVEENCHOURASIA01/precedent" \
      org.opencontainers.image.version="${VERSION}"

RUN groupadd --system --gid 10001 precedent \
    && useradd --system --uid 10001 --gid precedent --home-dir /app --shell /usr/sbin/nologin precedent
COPY --from=builder --chown=precedent:precedent /app/.venv /app/.venv
COPY --chown=precedent:precedent examples /app/examples
COPY --chown=precedent:precedent eval /app/eval

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PRECEDENT_API_HOST=0.0.0.0 \
    PRECEDENT_API_PORT=8000
WORKDIR /app
USER precedent:precedent
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status != 200)"]

ENTRYPOINT ["precedent"]
CMD ["serve"]
