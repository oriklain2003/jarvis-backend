# ---- Builder stage ----
FROM python:3.10.16-slim AS builder

WORKDIR /app

# Install uv (pinned version)
COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /usr/local/bin/uv

# Copy dependency files first for layer caching
COPY pyproject.toml uv.lock ./

# Install dependencies from lockfile into .venv
RUN uv sync --frozen --no-dev --no-install-project


# ---- Runtime stage ----
FROM python:3.10.16-slim

# Install tini for proper PID 1 signal handling
RUN apt-get update && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN groupadd -g 1000 appuser && useradd -r -u 1000 -g appuser appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv .venv

# Copy only necessary application files
COPY pyproject.toml uv.lock alembic.ini ./
COPY alembic/ alembic/
COPY app/ app/

# Set ownership
RUN chown -R appuser:appuser /app

USER appuser

# Activate venv via PATH
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE ${PORT:-8000}

ENTRYPOINT ["tini", "--"]
CMD alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
