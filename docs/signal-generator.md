# Signal Generator Service

Сканирует рынок, генерирует торговые сигналы на основе теханализа.

## Запуск

```bash
# Development
pip install -e .
python -m signal_generator.main

# Docker
docker build -t trading/signal-generator:latest -f Dockerfile ../..
docker run trading/signal-generator:latest
```

## Архитектура

```
src/signal_generator/
├── main.py           # Entry point, lifecycle
├── config.py         # Service-specific config
├── scheduler.py      # APScheduler jobs
└── scanner.py        # Market scanning logic
```

## Scheduler Jobs

### 1. Market Scan (`scan_job`)
- **Interval:** `SCAN_INTERVAL_MINUTES` (default: 15)
- **Flow:**
  1. Получить список топовых по объёму пар
  2. Для каждой пары:
     - Загрузить klines (15m, 1h, 4h)
     - Рассчитать индикаторы (RSI, MACD, EMA, BB)
     - Оценить technical score
     - Проверить higher TF alignment
     - Учесть funding rate
     - Если confidence ≥ 60% → сохранить в БД
  3. Опубликовать `SignalCreatedEvent` в RabbitMQ

### 2. Resolution Trigger (`resolve_trigger`)
- **Interval:** `RESOLVE_INTERVAL_MINUTES` (default: 30)
- Публикует `TriggerResolveEvent` → signal-tracker

## Technical Analysis

### Индикаторы
```python
indicators = {
    "rsi": 14-period RSI,
    "macd": MACD line,
    "macd_signal": Signal line,
    "ema_20": EMA 20,
    "ema_50": EMA 50,
    "ema_200": EMA 200,
    "bb_upper": Bollinger Bands upper,
    "bb_lower": Bollinger Bands lower,
    "atr": Average True Range,
}
```

### Scoring (0-100)
```
Base: 50
+ RSI < 30 (oversold): +20
+ MACD bullish: +20
+ EMA alignment: +20
+ Price < BB lower: +15
+ High volume: +10
- RSI > 70: -20
- etc.
```

### Confidence Adjustments
- **Higher TF aligned:** +15
- **Higher TF conflict:** -25
- **Funding favorable:** +10
- **Funding extreme:** -20

## RabbitMQ Events

**Published:**
- `signal.created` → telegram-bot, api-gateway (via DB)
- `trigger.resolve` → signal-tracker

**Consumed:** None (only scheduler)

## Configuration

```python
SCAN_INTERVAL_MINUTES = 15      # Scan frequency
MIN_CONFIDENCE = 60.0           # Minimum signal confidence
MIN_VOLUME_24H = 1_000_000      # Min volume filter
PRIMARY_TIMEFRAME = "15m"       # Main analysis TF
HIGHER_TIMEFRAMES = ["1h", "4h"]  # Trend confirmation
```

## Dependencies

- APScheduler (async scheduler)
- pandas, pandas-ta (technical analysis)
- trading-shared
