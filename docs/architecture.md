# Architecture

## Overview

Микросервисная архитектура с event-driven коммуникацией через RabbitMQ.

```
┌──────────────────────────────────────────────────────────────────────────┐
│                          K3s Cluster                                     │
│                                                                          │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐           │
│  │  api-gateway │  │   telegram   │  │   signal-generator   │           │
│  │   (REST API) │  │     -bot     │  │ (scheduler + scanner)│           │
│  └──────┬───────┘  └──────┬───────┘  └──────────┬───────────┘           │
│         │                 │                     │                        │
│         │                 └─────────────────────┘                        │
│         │                           │                                    │
│         │                    ┌──────▼───────┐                             │
│         │                    │   RabbitMQ   │◀── host:5672               │
│         │                    │   (AMQP)     │                             │
│         │                    └──────┬───────┘                             │
│         │                           │                                    │
│         │              ┌────────────┼────────────┐                      │
│         │              ▼            ▼            ▼                       │
│         │      ┌──────────┐ ┌──────────┐ ┌──────────┐                  │
│         │      │ order-   │ │ signal-  │ │websocket │                  │
│         │      │ executor │ │ tracker  │ │ -service │                  │
│         │      └────┬─────┘ └──────────┘ └──────────┘                  │
│         │           │                                                  │
│         └───────────┼──────────────────────────────────────────────┘
│                     │                                                  │
└─────────────────────┼──────────────────────────────────────────────────┘
                      │
            ┌─────────▼──────────┐
            │    PostgreSQL      │◀── host:5432
            └────────────────────┘
```

## Services

| Service | Responsibility | Scale |
|---------|---------------|-------|
| api-gateway | REST API, клиентский интерфейс, mode control | 2+ replicas |
| signal-generator | Периодический скан рынка, BOS/CHOCH анализ, Morning Briefing | 1 (scheduler) |
| signal-tracker | Резолюция сигналов | 1 |
| order-executor | Исполнение ордеров | 1-2 |
| telegram-bot | Уведомления, кнопки, режим управления | 1 |
| websocket-service | Real-time цены | 1 |

## Trading Session

### ACTIVE Mode (09:00–18:00 UTC+5, Алматы)
- Сканер запускается каждые 15 минут
- Сигналы сохраняются в БД и отправляются в Telegram
- `expires_at` сигналов ограничен 18:00

### QUIET Mode (18:00–09:00)
- Сканер работает каждые 15 минут, НО:
  - Не создаёт PENDING сигналов
  - Не отправляет уведомления
  - Собирает данные (OI, liquidations, funding, market structure) в `MarketDataCache`
- Данные используются для **Morning Briefing** в 9:00

### Manual Override
- Telegram: `/mode quiet [hours]` / `/mode active`
- API: `POST /api/v1/mode {"mode": "quiet|active"}`
- Переопределение сохраняется в `system_state` (PostgreSQL) и переживает рестарт

## Communication

### REST API (Sync)
```
Client → API Gateway → Database → Response
```

### Events (Async via RabbitMQ)
```
signal-generator ──► signal.created ──► telegram-bot
                                            ↓
                                         [кнопка Approve]
                                            ↓
api-gateway ────────► signal.approved ──► order-executor
                                            ↓
                                         trade.executed ──► telegram-bot

api-gateway ───────► trigger.scan ────► signal-generator   (ручной /scan)
api-gateway ───────► position.close_request ──► order-executor   (закрытие)
                                            ↓
                                         trade.closed ──► telegram-bot

signal-generator ──► trigger.resolve ──► signal-tracker
                                            ↓
                                         signals.resolved ──► telegram-bot

api-gateway ───────► mode.changed ────► signal-generator   (ручное переключение)

signal-generator ──► morning.briefing ──► telegram-bot     (утренний отчёт)
```

## Event Schema

All events inherit from `BaseEvent`:
```python
{
    "event_id": "uuid",
    "event_type": "signal.created",
    "timestamp": "2024-01-01T00:00:00Z",
    "version": "1.0"
}
```

### New Events

| Event | Direction | Payload |
|-------|-----------|---------|
| `mode.changed` | api-gateway → signal-generator | `mode`, `source`, `override_until` |
| `morning.briefing` | signal-generator → telegram-bot | `btc_price_open/close`, `top_movers`, `funding_spikes`, `liquidations`, `setups` |

## Data Storage

### PostgreSQL
- **TradeSignal** (сигналы)
- **ExecutedTrade** (сделки)
- **SignalOutcome** (результаты)
- **MarketContext** (контекст при генерации: BOS/CHOCH, OI, liquidations, BTC correlation)
- **MarketDataCache** (кэш + overnight snapshots)
- **SystemState** (персистентное состояние системы: trading mode, overrides)

### Redis
- `price:{SYMBOL}` → текущая цена (TTL 60s)

## External Services

| Service | Host | Port |
|---------|------|------|
| PostgreSQL | host server | 5432 |
| RabbitMQ | host server | 5672 |
| Redis | host server | 6379 |
| Binance REST | api.binance.com | 443 |
| Binance WebSocket | fstream.binance.com | 443 |

## Deployment

```bash
# Apply all manifests
kubectl apply -f infra/k8s/namespace.yaml
kubectl apply -f infra/k8s/configmap.yaml
kubectl apply -f infra/k8s/secrets.yaml      # Update values first!
kubectl apply -f infra/k8s/

# Check status
kubectl get pods -n trading
kubectl logs -n trading -l app=api-gateway
```
