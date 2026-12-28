FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

ENV UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
# Dockerfile.dockerignore restricts the context to runtime sources and assets.
# Install in a single layer so vfs-based CI runners also fit small disks.
COPY . .
RUN --mount=type=secret,id=ca,target=/etc/ssl/certs/ca-certificates.crt \
    uv sync --system-certs --frozen --no-dev --no-editable --no-cache \
    && chmod -R a+rX /app \
    && useradd --uid 10001 --no-create-home sqlclaw \
    && mkdir -p reports/eval && chown sqlclaw reports/eval
USER sqlclaw
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--no-access-log"]
