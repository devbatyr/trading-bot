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
COPY services/llm-filter/pyproject.toml .
COPY services/llm-filter/src/ ./src/
RUN pip install -e .

# Run
CMD ["python", "-m", "llm_filter.main"]
