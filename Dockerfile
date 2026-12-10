FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.26 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY payrollpilot ./payrollpilot
ENV PATH="/app/.venv/bin:$PATH"
CMD ["uvicorn", "payrollpilot.api:app", "--host", "0.0.0.0", "--port", "8000"]
