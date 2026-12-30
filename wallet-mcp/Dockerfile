FROM ghcr.io/astral-sh/uv:0.12 AS uv

FROM python:3.14-slim
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY server.py ./
COPY data ./data
RUN useradd --uid 10001 --no-create-home app
USER 10001
ENV PATH=/app/.venv/bin:$PATH HOST=0.0.0.0 PORT=8100
EXPOSE 8100
CMD ["python", "server.py"]
