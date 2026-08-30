# Architecture

## Overview

Микросервисная архитектура с event-driven коммуникацией через RabbitMQ.

```
┌─────────────────────────────────────────────────────────────────┐
│                        K3s Cluster                              │
│                                                                 │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────┐      │
│  │  api-gateway │  │   telegram   │  │ signal-generator │      │
│  │   (REST API) │  │     -bot     │  │   (scheduler)    │      │
│  └──────┬───────┘  └──────┬───────┘  └────────┬─────────┘      │
│         │                 │                   │                │
│         │                 └───────────────────┘                │
│         │                           │                          │
│         │                    ┌──────▼───────┐                   │
│         │                    │   RabbitMQ   │◀── host:5672      │
│         │                    │   (AMQP)     │                   │
│         │                    └──────┬───────┘                   │
│         │                           │                          │
│         │              ┌────────────┼────────────┐             │
│         │              ▼            ▼            ▼             │
│         │      ┌──────────┐ ┌──────────┐ ┌──────────┐        │
│         │      │ order-   │ │ signal-  │ │websocket │        │
│         │      │ executor │ │ tracker  │ │ -service │        │
│         │      └────┬─────┘ └──────────┘ └──────────┘        │
│         │           │                                        │
│         └───────────┼──────────────────────────────────────┘
│                     │                                        │
└─────────────────────┼────────────────────────────────────────┘
                      │
            ┌─────────▼──────────┐
            │    PostgreSQL      │◀── host:5432
            └────────────────────┘
```

## Services

| Service | Responsibility | Scale |
|---------|---------------|-------|
| api-gateway | REST API, клиентский интерфейс | 2+ replicas |
| signal-generator | Периодический скан рынка | 1 (scheduler) |
| signal-tracker | Резолюция сигналов | 1 |
| order-executor | Исполнение ордеров | 1-2 |
| telegram-bot | Уведомления, кнопки | 1 |
| websocket-service | Real-time цены | 1 |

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

signal-generator ──► trigger.resolve ──► signal-tracker
                                            ↓
                                         signals.resolved ──► telegram-bot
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

## Data Storage

### PostgreSQL
- TradeSignal (сигналы)
- ExecutedTrade (сделки)
- SignalOutcome (результаты)
- MarketContext (контекст при генерации)

### Redis
- price:{SYMBOL} → текущая цена (TTL 60s)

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
