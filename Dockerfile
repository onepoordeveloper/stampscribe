# Single image for both the API and the workers — the command selects the role.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"

# Pre-create the model cache dir so a named volume mounted there inherits
# appuser ownership instead of defaulting to root.
RUN useradd --create-home appuser \
    && mkdir -p /home/appuser/.cache \
    && chown -R appuser /home/appuser /app
USER appuser

# API (default). Workers override with:
#   celery -A stampscribe.worker.tasks worker --loglevel=info
CMD ["uvicorn", "stampscribe.api.main:app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
