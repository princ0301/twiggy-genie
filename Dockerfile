FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates bash \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv \
    && uv sync --frozen --no-dev
COPY backend ./backend
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY main.py ./main.py
COPY scripts ./scripts
COPY 1797832421911-twiggy_genie_v1.zip ./1797832421911-twiggy_genie_v1.zip
EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
