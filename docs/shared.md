# Shared Library

Общие модули для всех сервисов trading platform.

## Установка

```bash
cd shared
pip install -e .
```

## Структура

```
src/shared/
├── models/          # SQLAlchemy ORM модели
├── events/          # Pydantic схемы для RabbitMQ
├── mq/              # RabbitMQ клиент (aio-pika)
├── binance_client.py
├── config.py
├── database.py
└── logger.py
```

## Модели БД

### TradeSignal
Основная сущность торгового сигнала.

```python
signal = TradeSignal(
    symbol="BTCUSDT",
    direction="long",  # or "short"
    status="pending",  # pending, approved, rejected, executed, expired
    entry_price=50000.0,
    stop_loss=49000.0,
    take_profit=52000.0,
    confidence_score=75.0,
)
```

### ExecutedTrade
Исполненная сделка.

```python
trade = ExecutedTrade(
    signal_id=1,
    symbol="BTCUSDT",
    direction="long",
    status="open",
    entry_price=50000.0,
    entry_quantity=0.1,
)
```

### SignalOutcome
Результат сигнала (TP hit / SL hit / Neutral).

### MarketContext
Контекст рынка при генерации сигнала (BOS/CHOCH, OI, liquidations, BTC correlation).

### MarketDataCache
Кэш рыночных данных + overnight snapshots для Morning Briefing.

### SystemState
Персистентное состояние системы (trading mode, manual overrides).

```python
state = SystemState(
    key="trading_mode",
    value={"mode": "active", "source": "auto", "override_until": None}
)
```

## События (Events)

Используются для коммуникации между сервисами через RabbitMQ.

```python
from shared.events import SignalCreatedEvent, SignalApprovedEvent

# Публикация
event = SignalCreatedEvent(
    signal_id=1,
    symbol="BTCUSDT",
    direction="long",
    confidence=75.0,
    ...
)
await mq_client.publish(ROUTING_KEY_SIGNAL_CREATED, event)

# Подписка
await mq_client.subscribe(QUEUE_SIGNAL_CREATED, handler)
```

### Новые события

| Event | Поля | Publisher | Consumer |
|-------|------|-----------|----------|
| `ModeChangedEvent` | `mode`, `source`, `override_until` | api-gateway | signal-generator |
| `MorningBriefingEvent` | `btc_price_open/close`, `top_movers`, `funding_spikes`, `liquidations`, `structure_notes`, `potential_setups` | signal-generator | telegram-bot |

## RabbitMQ Client

```python
from shared.mq import get_rabbitmq_client

client = await get_rabbitmq_client()
await client.publish(routing_key, event)
await client.subscribe(queue, handler)
```

### Queues

- `signal.created`
- `signal.approved`
- `signal.rejected`
- `signals.resolved`
- `trigger.resolve`
- `trigger.scan`
- `trade.executed`
- `trade.closed`
- `position.update`
- `position.close_request`
- `mode.changed`
- `morning.briefing`

## Binance Client

```python
from shared.binance_client import BinanceFuturesClient

client = BinanceFuturesClient()

# Methods
client.get_account_balance("USDT")
client.get_klines("BTCUSDT", "15m", limit=200)
client.get_ticker_price("BTCUSDT")
client.get_funding_rate("BTCUSDT")
client.get_open_interest("BTCUSDT")           # NEW
client.get_liquidation_orders("BTCUSDT")      # NEW
client.place_market_order(symbol, side, quantity)
client.place_stop_loss_order(symbol, side, quantity, stop_price)
client.place_take_profit_order(symbol, side, quantity, stop_price)
```

## Database

```python
from shared.database import get_db, init_db

# Инициализация (создание таблиц)
init_db()

# Получение сессии
with get_db() as db:
    signals = db.query(TradeSignal).all()
```

## Configuration

```python
from shared.config import get_config

config = get_config()

# Доступные поля
config.database_url
config.rabbitmq_url
config.binance_api_key
config.dry_run
config.risk_per_trade
config.leverage
config.trading_session_start   # "09:00"
config.trading_session_end     # "18:00"
config.trading_timezone        # "Asia/Almaty"
config.quiet_mode_collect_data # True
```

## Logging

```python
from shared.logger import get_logger

logger = get_logger(__name__)
logger.info("Message", key="value", count=42)
```

## Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `DATABASE_URL` | PostgreSQL connection | required |
| `RABBITMQ_URL` | RabbitMQ connection | required |
| `REDIS_URL` | Redis connection | required |
| `BINANCE_API_KEY` | Binance API key | required |
| `BINANCE_API_SECRET` | Binance API secret | required |
| `BINANCE_TESTNET` | Use testnet | false |
| `DRY_RUN` | Simulation mode | true |
| `LOG_LEVEL` | Logging level | INFO |
| `TRADING_SESSION_START` | Начало сессии | 09:00 |
| `TRADING_SESSION_END` | Конец сессии | 18:00 |
| `TRADING_TIMEZONE` | Часовой пояс | Asia/Almaty |
