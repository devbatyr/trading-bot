# WebSocket Service

Real-time цены через Binance WebSocket.

## Запуск

```bash
# Development
pip install -e .
uvicorn websocket_service.main:app --reload --port 8001

# Docker
docker build -t trading/websocket-service:latest -f Dockerfile ../..
docker run -p 8001:8001 trading/websocket-service:latest
```

## Архитектура

```
src/websocket_service/
├── main.py           # FastAPI app
└── client.py         # Binance WebSocket client
```

## Flow

```
Binance WebSocket → Price Update → Redis (TTL 60s)
                          ↓
                    HTTP API (GET /price/{symbol})
```

## Endpoints

```
GET /health              # Health + connection status
GET /price/{symbol}      # Current price
POST /subscribe          # Subscribe to symbol
POST /unsubscribe        # Unsubscribe from symbol
```

## Redis Schema

```
Key: price:{SYMBOL}
Value: {"price": 50000.0, "timestamp": 1234567890}
TTL: 60 seconds
```

## WebSocket Connection

- URL: `wss://fstream.binance.com/stream?streams=btcusdt@ticker,ethusdt@ticker,...`
- Auto-reconnect с exponential backoff
- Resubscribe при переподключении

## Auto-Subscribe

При старте автоматически подписывается на:
- BTCUSDT
- ETHUSDT
- SOLUSDT

## Добавление пары

```bash
curl -X POST http://localhost:8001/subscribe \
  -H "Content-Type: application/json" \
  -d '{"symbol": "ADAUSDT"}'
```

## Configuration

```python
REDIS_URL = "redis://localhost:6379/0"
RECONNECT_DELAY = 1           # initial (seconds)
MAX_RECONNECT_DELAY = 60      # max (seconds)
```

## Dependencies

- FastAPI + Uvicorn
- websocket-client
- redis-py
- trading-shared
