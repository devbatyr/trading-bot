# API Gateway

REST API для управления торговой платформой.

## Запуск

```bash
# Development
pip install -e .
uvicorn api_gateway.main:app --reload

# Docker
docker build -t trading/api-gateway:latest -f Dockerfile ../..
docker run -p 8000:8000 trading/api-gateway:latest
```

## Endpoints

### Health
```
GET /health          # Health check
GET /ready           # K8s readiness probe
```

### Signals
```
GET    /api/v1/signals?status=pending&limit=100
GET    /api/v1/signals/{id}
POST   /api/v1/signals/scan           # Trigger scan (async)
POST   /api/v1/signals/{id}/approve   # Approve signal
POST   /api/v1/signals/{id}/reject    # Reject signal
GET    /api/v1/signals/counts/by-status
```

### Positions
```
GET    /api/v1/positions/open
GET    /api/v1/positions/history?limit=100
POST   /api/v1/positions/{id}/close
GET    /api/v1/positions/summary
```

### Stats
```
GET    /api/v1/stats/summary
GET    /api/v1/stats/accuracy
GET    /api/v1/stats/missed?min_profit=1.0
GET    /api/v1/stats/performance/daily?days=30
POST   /api/v1/stats/backtest          # Placeholder
```

### Account
```
GET    /api/v1/account/status
GET    /api/v1/account/settings
PUT    /api/v1/account/settings
GET    /api/v1/account/exchange-info
```

## Архитектура

```
src/api_gateway/
├── main.py           # FastAPI app, lifespan
├── deps.py           # DB dependency injection
├── mq.py             # RabbitMQ publisher
└── routers/
    ├── health.py     # Health checks
    ├── signals.py    # Signal management
    ├── positions.py  # Position operations
    ├── stats.py      # Statistics
    └── account.py    # Account info
```

## Поток данных

```
User Request → Router → DB Session → Response
                      ↓
               RabbitMQ (async events)
                      ↓
            signal-approved → order-executor
```

## Миграции БД

```bash
# Создать миграцию
alembic revision --autogenerate -m "description"

# Применить
alembic upgrade head

# Откатить
alembic downgrade -1
```

В K8s миграции запускаются в initContainer перед стартом приложения.

## RabbitMQ Events

**Published:**
- `signal.approved` → order-executor
- `signal.rejected` → (logging)

**Not consumed** (pure REST API)

## Dependencies

- FastAPI + Uvicorn
- SQLAlchemy 2.0
- Alembic (migrations)
- trading-shared (models, events, mq)
