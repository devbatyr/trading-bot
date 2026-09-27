# WebSocket Service

Микросервис получения котировок Binance Futures в реальном времени через WebSocket поток и кэширования их в Redis.

---

## Запуск сервиса

### Локальная разработка
```bash
cd services/websocket-service
pip install -e .
uvicorn websocket_service.main:app --reload --port 8001
```

### Docker
```bash
docker build -t trading/websocket-service:latest -f services/websocket-service/Dockerfile .
docker run -p 8001:8001 --env-file .env trading/websocket-service:latest
```

---

## Архитектура сервиса

```
services/websocket-service/src/websocket_service/
├── main.py                # FastAPI приложение, REST-интерфейс проверки цен
├── config.py              # Конфигурация Redis и WebSocket потока
└── client.py              # Асинхронный клиент Binance Futures WebSocket (fstream)
```

---

## Поток данных (Flow)

```
Binance Futures WebSocket (fstream.binance.com)
                     │
         Live Ticker Data Update
                     │
       Запись в Redis (Ключ price:{SYMBOL}, TTL 60s)
                     │
           Внутренний REST API (Порт 8001)
          GET /price/{symbol} ──► Быстрый ответ
```

---

## REST Эндпоинты

- `GET /health` — проверка статуса сервиса и подключения к WebSocket.
- `GET /price/{symbol}` — получение текущей кэшированной цены символа.
- `POST /subscribe` — динамическая подписка на тикер новой монеты:
  ```json
  {"symbol": "SOLUSDT"}
  ```
- `POST /unsubscribe` — отписка от тикера.

---

## Схема данных в Redis

- **Ключ:** `price:{SYMBOL}` (например, `price:BTCUSDT`)
- **Значение:** JSON строка `{"price": 64500.50, "timestamp": 1727450000}`
- **TTL:** 60 секунд

---

## Особенности подключения

- Потоковый URL: `wss://fstream.binance.com/stream?streams=btcusdt@ticker,ethusdt@ticker,...`
- Автоматическое восстановление соединения (Auto-reconnect) с экспоненциальной задержкой.
- Автоматическая повторная подписка на активные пары при переподключении.
- При старте сервис автоматически подписывается на базовые высоколиквидные активы (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`).
