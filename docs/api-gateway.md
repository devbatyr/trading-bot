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
POST   /api/v1/positions/{id}/close   # асинхронно: публикует position.close_request
GET    /api/v1/positions/summary
```

`/positions/open` возвращает для каждой позиции поля `notional` (полный размер
позиции в USDT) и `margin` (замороженные деньги = notional / leverage).

`POST /positions/{id}/close` **не закрывает напрямую** — публикует событие
`position.close_request`, которое исполняет order-executor. Ответ возвращает
`success=true` сразу (закрытие обрабатывается асинхронно).

### Mode Control
```
GET    /api/v1/mode                    # Получить текущий режим (active/quiet)
POST   /api/v1/mode                    # Установить режим
```

**POST /api/v1/mode** body:
```json
{
  "mode": "quiet",
  "until": "2026-09-09T10:00:00Z"   // опционально
}
```

Response:
```json
{
  "mode": "quiet",
  "source": "manual_api",
  "override_until": "2026-09-09T10:00:00Z"
}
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
    ├── account.py    # Account info
    └── mode.py       # Trading mode control
```

## Поток данных

```
User Request → Router → DB Session → Response
                      ↓
               RabbitMQ (async events)
                      ↓
    signal-approved → order-executor (вход в сделку)
    trigger.scan → signal-generator (ручной скан)
    position.close_request → order-executor (закрытие)
    mode.changed → signal-generator (переключение режима)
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
- `signal.approved` → order-executor (вход в сделку)
- `signal.rejected` → (logging)
- `trigger.scan` → signal-generator (ручной скан)
- `position.close_request` → order-executor (закрытие позиции)
- `mode.changed` → signal-generator (ручное переключение режима)

**Not consumed** (pure REST API)

## Dependencies

- FastAPI + Uvicorn
- SQLAlchemy 2.0
- Alembic (migrations)
- trading-shared (models, events, mq)
