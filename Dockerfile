FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Dependencies first so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

# Unprivileged app user. The process starts as root only to chown the Fly volume (mounted
# root-owned at /data), then web.main() switches to this uid before serving.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FOOD_DB_PATH=/data/food.db \
    FOOD_RUN_AS_UID=10001 \
    PORT=8080

EXPOSE 8080
CMD ["python", "-m", "food_mcp.web"]
