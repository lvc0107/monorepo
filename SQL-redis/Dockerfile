FROM python:3.14-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.12 /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Resolve only the API runtime packages against the project's locked versions.
RUN uv export --locked --no-dev --no-emit-project --no-hashes -o constraints.txt \
    && uv venv /opt/venv \
    && uv pip install --python /opt/venv/bin/python -c constraints.txt \
        fastapi uvicorn sqlalchemy asyncpg greenlet redis python-dotenv pydantic

FROM python:3.14-slim AS runtime
WORKDIR /app
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=builder /opt/venv /opt/venv
COPY api.py repository.py ./
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
