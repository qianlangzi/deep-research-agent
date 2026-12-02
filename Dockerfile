ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE} AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

FROM ${PYTHON_IMAGE}
WORKDIR /app
RUN groupadd --system --gid 10001 research && \
    useradd --system --uid 10001 --gid 10001 research && \
    install -d -o research -g research -m 0700 /data
COPY --from=build /app/.venv /app/.venv
COPY research ./research
ENV PATH="/app/.venv/bin:${PATH}" \
    RESEARCH_DATA_DIR=/data \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "research.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "15"]
