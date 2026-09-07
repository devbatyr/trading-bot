FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# Copy shared library first
COPY shared/ /app/shared/
RUN pip install -e /app/shared

# Copy and install service
COPY services/api-gateway/pyproject.toml .
COPY services/api-gateway/src/ ./src/
COPY services/api-gateway/alembic.ini .
COPY services/api-gateway/alembic/ ./alembic/
RUN pip install -e .

# Expose port
EXPOSE 8000

# Run with uvicorn
CMD ["uvicorn", "api_gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
