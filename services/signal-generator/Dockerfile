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
COPY services/signal-generator/pyproject.toml .
RUN pip install -e .

COPY services/signal-generator/src/ ./src/

# Run
CMD ["python", "-m", "signal_generator.main"]
