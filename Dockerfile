FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Create an unprivileged non-root user for container execution
RUN groupadd --system appgroup && useradd --system --gid appgroup --home-dir /app appuser

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir . && chown -R appuser:appgroup /app

USER appuser

EXPOSE 8000

CMD ["python", "-m", "mcp_server.cli", "run-sse", "--host", "0.0.0.0", "--port", "8000"]
