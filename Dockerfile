FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /uvx /usr/local/bin/
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client nodejs npm \
    && rm -rf /var/lib/apt/lists/* && git config --system --add safe.directory '*'
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --all-extras --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --all-extras
ENV DATA_DIR=/app/data WORKSPACE_DIR=/app/workspace NOTES_DIR=/app/data/vault
CMD ["uv", "run", "--no-sync", "assistant", "run"]
