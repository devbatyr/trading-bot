# Order Executor Service

Исполняет торговые ордера на Binance Futures.

## Запуск

```bash
# Development
pip install -e .
python -m order_executor.main

# Docker
docker build -t trading/order-executor:latest -f Dockerfile ../..
docker run trading/order-executor:latest
```

## Архитектура

```
src/order_executor/
├── main.py           # Entry point
├── executor.py       # Order execution logic
└── consumer.py       # RabbitMQ consumer
```

## Flow

### 1. Signal Approved Event
```
signal.approved (MQ)
    ↓
Получить сигнал из БД
    ↓
Рассчитать размер позиции
    ↓
Установить leverage
    ↓
Entry order (MARKET)
    ↓
Stop Loss order (STOP_MARKET)
    ↓
Take Profit order (TAKE_PROFIT_MARKET)
    ↓
Создать ExecutedTrade в БД
    ↓
trade.executed (MQ)
```

### 2. Position Sizing

```python
risk_amount = account_balance * risk_per_trade  # default: 2%
risk_per_unit = abs(entry - stop_loss)
position_size = risk_amount / risk_per_unit
```

Пример:
- Баланс: $10,000
- Риск: 2% = $200
- Entry: $50,000
- SL: $49,000 (риск $1,000 на 1 BTC)
- Размер позиции: $200 / $1,000 = 0.2 BTC

### 3. Order Types

| Order | Type | Purpose |
|-------|------|---------|
| Entry | MARKET | Быстрый вход по рынку |
| SL | STOP_MARKET | Закрытие при достижении стопа |
| TP | TAKE_PROFIT_MARKET | Закрытие при достижении тейка |

## RabbitMQ Events

**Published:**
- `trade.executed` → telegram-bot
- `trade.closed` → (logging)

**Consumed:**
- `signal.approved` от API Gateway
- `position.close_request` (optional)

## DRY_RUN Mode

При `DRY_RUN=true` ордера не исполняются, только логируются:
```
DRY RUN: Market order
  Symbol: BTCUSDT
  Side: BUY
  Quantity: 0.2
```

## Error Handling

- Binance API errors → логирование, повтор при необходимости
- Недостаточно margin → уведомление в логи
- Leverage limit → fallback к max доступному

## Dependencies

- python-binance
- trading-shared
