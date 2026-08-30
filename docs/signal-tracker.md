# Signal Tracker Service

Резолюция истёкших сигналов - определяет TP hit / SL hit / Neutral.

## Запуск

```bash
# Development
pip install -e .
python -m signal_tracker.main

# Docker
docker build -t trading/signal-tracker:latest -f Dockerfile ../..
docker run trading/signal-tracker:latest
```

## Архитектура

```
src/signal_tracker/
├── main.py           # Entry point
├── resolver.py       # Resolution logic
└── consumer.py       # RabbitMQ consumer
```

## Логика работы

### Резолюция сигнала

1. Получить сигналы без outcome (approved/rejected/expired)
2. Загрузить историю цен за window (default: 4h)
3. Проверить:
   - Цена достигла TP?
   - Цена достигла SL?
   - Какое событие было первым?
4. Записать outcome в БД
5. Опубликовать `SignalsResolvedEvent`

### Алгоритм определения outcome

```python
if TP_hit and not SL_hit:
    outcome = "tp_hit"
elif SL_hit and not TP_hit:
    outcome = "sl_hit"
elif TP_hit and SL_hit:
    # Определяем по порядку свечей
    outcome = tp_first ? "tp_hit" : "sl_hit"
else:
    # Ничего не достигнуто
    if profit_pct < 0.5%:
        outcome = "neutral"
    else:
        outcome = "positive" / "negative"
```

## RabbitMQ Events

**Published:**
- `signals.resolved` → telegram-bot

**Consumed:**
- `trigger.resolve` от signal-generator

## Stats API

```python
# Accuracy statistics
{
    "total": 100,
    "tp_hit": 25,      # 25%
    "sl_hit": 35,      # 35%
    "neutral": 40,     # 40%
    "avg_max_profit": 2.5%,
    "avg_max_loss": -1.2%,
}

# Missed signals (rejected but profitable)
[
    {
        "signal_id": 42,
        "symbol": "BTCUSDT",
        "max_profit_pct": 3.5,
    }
]
```

## Dependencies

- trading-shared
