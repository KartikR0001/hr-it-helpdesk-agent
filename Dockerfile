# One image for both services; docker-compose.yml picks the command.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/srv/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY app app
COPY mcp_server mcp_server
COPY policies policies

# Volumes mounted on these folders take over their owner, so the app can write without root.
RUN useradd --create-home helpdesk \
    && mkdir -p .data /home/helpdesk/.cache \
    && chown -R helpdesk .data /home/helpdesk/.cache
USER helpdesk
