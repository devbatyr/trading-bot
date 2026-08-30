# Telegram Bot Service

Telegram-интерфейс для уведомлений и управления.

## Запуск

```bash
# Development
pip install -e .
python -m telegram_bot.main

# Docker
docker build -t trading/telegram-bot:latest -f Dockerfile ../..
docker run trading/telegram-bot:latest
```

## Архитектура

```
src/telegram_bot/
├── main.py           # Entry point
├── bot.py            # Bot implementation
└── consumer.py       # RabbitMQ consumer
```

## Команды

```
/start      - Список команд
/status     - Баланс аккаунта
/signals    - Список pending сигналов
/pending    - Pending с кнопками Approve/Reject
/positions  - Открытые позиции
/report     - Общая статистика
/approved   - Исполненные сигналы
/rejected   - Отклонённые сигналы
/missed     - Упущенные прибыльные сигналы
```

## Callbacks

Inline кнопки:
- `approve_{id}` → POST /api/v1/signals/{id}/approve
- `reject_{id}` → POST /api/v1/signals/{id}/reject

## Уведомления

### New Signal
```
🚨 New Signal #123

🟢 BTCUSDT | LONG
Confidence: 75.0%

Entry: $50,000.00
SL: $49,000.00
TP: $52,000.00
R:R = 1:2.0

[✅ Approve] [❌ Reject]
```

### Trade Executed
```
✅ Trade Executed

Symbol: BTCUSDT
Direction: LONG
Entry: $50,000.00
Size: 0.200000
Leverage: 3x
```

### Signals Resolved
```
📊 Signals Resolved

Total: 10
✅ TP Hit: 3
❌ SL Hit: 4
⚪ Neutral: 3
```

## RabbitMQ Events

**Published:** None

**Consumed:**
- `signal.created` → уведомление о новом сигнале
- `trade.executed` → уведомление об исполнении
- `signals.resolved` → сводка резолюций

## HTTP to API Gateway

Бот делает HTTP запросы к API Gateway:
```python
# Пример: approve через кнопку
async with httpx.AsyncClient() as client:
    response = await client.post(
        f"{API_BASE}/api/v1/signals/{id}/approve"
    )
```

## Configuration

```python
TELEGRAM_ENABLED = true
TELEGRAM_BOT_TOKEN = "xxx"
TELEGRAM_CHAT_ID = "xxx"
```

## Dependencies

- python-telegram-bot >= 20.0
- httpx (HTTP client)
- trading-shared
