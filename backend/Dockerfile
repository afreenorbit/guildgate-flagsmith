FROM python:3.14-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.11.12 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock README.md ./

# --- runtime image: the bot + HTTP server ------------------------------------------------
FROM base AS runtime
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
ENV GUILDGATE_DATABASE_PATH=/data/guildgate.sqlite3
VOLUME ["/data"]
EXPOSE 8080
CMD ["guildgate"]

# --- test image: unit + live tests against the compose Flagsmith --------------------------
FROM base AS test
RUN uv sync --frozen --no-install-project
COPY src ./src
COPY tests ./tests
COPY scripts ./scripts
RUN uv sync --frozen
CMD ["pytest", "-q"]
