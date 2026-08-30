FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy shared library first
COPY shared/ /app/shared/
RUN pip install -e /app/shared

# Copy and install service
COPY services/websocket-service/pyproject.toml .
RUN pip install -e .

COPY services/websocket-service/src/ ./src/

# Expose port
EXPOSE 8001

# Run
CMD ["uvicorn", "websocket_service.main:app", "--host", "0.0.0.0", "--port", "8001"]
