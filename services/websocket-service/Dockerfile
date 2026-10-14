FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# pip: tolerate slow/flaky mirrors instead of stalling silently
ENV PIP_DEFAULT_TIMEOUT=60 PIP_RETRIES=10 PIP_DISABLE_PIP_VERSION_CHECK=1

# Pinned third-party dependencies first: this layer only changes when requirements change
COPY shared/requirements.txt /tmp/shared-requirements.txt
RUN pip install --no-cache-dir -r /tmp/shared-requirements.txt

# Shared library (no dependency resolution, everything is pinned above)
COPY shared/ /app/shared/
RUN pip install --no-deps -e /app/shared

# Service dependencies (pinned), then the service itself
COPY services/websocket-service/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY services/websocket-service/pyproject.toml .
COPY services/websocket-service/src/ ./src/
RUN pip install --no-deps -e .

# Expose port
EXPOSE 8001

# Run
CMD ["uvicorn", "websocket_service.main:app", "--host", "0.0.0.0", "--port", "8001"]
