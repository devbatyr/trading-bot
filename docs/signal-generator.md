# Signal Generator Service

Сканирует рынок, генерирует торговые сигналы на основе теханализа. Управляет торговой сессией (ACTIVE / QUIET) и отправляет утренний брифинг.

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
├── main.py           # Entry point, lifecycle, mode change listener
├── config.py         # Service-specific config
├── scheduler.py      # APScheduler jobs + mode transitions + morning briefing
├── scanner.py        # Market scanning logic, BOS/CHOCH, OI, liquidations
├── session.py        # TradingSessionManager: timezone-aware mode detection
└── briefing.py       # MorningBriefingBuilder: overnight data aggregation
```

## Trading Session Modes

### ACTIVE (09:00–18:00 UTC+5, Алматы)
- Сканер работает каждые 15 минут
- Сигналы сохраняются в БД и отправляются в Telegram с кнопками Approve/Reject
- `expires_at` сигналов ограничен 18:00 (конец торгового дня)

### QUIET (18:00–09:00 + вручную)
- Сканер работает каждые 15 минут, НО:
  - Не создаёт PENDING сигналов
  - Не отправляет уведомления в Telegram
  - Собирает данные (indicators, OI, liquidations, funding) в `MarketDataCache`
- Данные используются для утреннего брифинга

### Ручное управление
```bash
# API
POST /api/v1/mode {"mode": "quiet", "until": "2026-09-09T10:00:00Z"}
POST /api/v1/mode {"mode": "active"}
GET  /api/v1/mode

# Telegram
/mode quiet 8        # quiet на 8 часов
/mode active         # вернуть активный режим
/mode                # показать текущий режим
```

## Scheduler Jobs

### 1. Market Scan (`scan_job`)
- **Interval:** `SCAN_INTERVAL_MINUTES` (default: 15)
- **Behavior:**
  - ACTIVE: `scan_and_publish(quiet=False)` → сигналы в Telegram
  - QUIET: `scan_and_publish(quiet=True)` → snapshot'ы в БД

### 2. Resolution Trigger (`resolve_trigger`)
- **Interval:** `RESOLVE_INTERVAL_MINUTES` (default: 30)
- Публикует `TriggerResolveEvent` → signal-tracker

### 3. Mode Transition (`mode_transition`)
- **Trigger:** CronTrigger 9:00 и 18:00 по `Asia/Almaty`
- При переходе quiet→active генерирует и публикует MorningBriefingEvent

### 4. Manual Mode Listener (`mode.changed` queue)
- Подписка на RabbitMQ очередь `mode.changed`
- Обновляет TradingSessionManager при ручном переключении

## Morning Briefing

Отправляется автоматически в 9:00 по Алматы при переходе из QUIET в ACTIVE.

**Содержание:**
- 📈 BTC: цена открытия/закрытия ночной сессии, % изменения
- 🔥 Top 3 Movers: самые активные пары по объёму и движению цены
- ⚡ Funding Spikes: пары с экстремальным funding (>10% annualized)
- 💥 Liquidations: суммарные ликвидации long/short
- 📐 Market Structure: BOS/CHOCH для BTC
- 🎯 Potential Setups: пары с выравненной структурой + RSI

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

### Market Structure (BOS / CHOCH)
- Используется `scipy.signal.argrelextrema` для поиска swing points
- **BOS** (Break of Structure): цена пробивает предыдущий swing high/low в направлении тренда
- **CHOCH** (Change of Character): цена пробивает предыдущий swing low/high против тренда (признак разворота)
- Сигналы отфильтровываются: если направление противоположно BOS — сигнал не создаётся

### Open Interest + Liquidations
- `get_open_interest(symbol)` — текущий OI
- `get_liquidation_orders(symbol, start_time, end_time)` — агрегация за 4 часа
- Бонус к confidence при heavy liquidation cascade в противоположном направлении (mean-reversion)

### BTC Correlation
- Рассчитывается корреляция 15-минутных returns актива с BTC за последние 24 часа (96 свечей)
- **high** (>0.7), **medium** (0.3–0.7), **low** (<0.3)
- При высокой корреляции — штраф к confidence если BTC тренд против сигнала

### Scoring (0–100)
```
Base: 50
+ RSI < 30 (oversold): +20
+ MACD bullish: +20
+ EMA alignment: +20
+ Price < BB lower: +15
+ High volume: +10
+ Market structure aligned (BOS): +10
+ Liquidation washout (mean-reversion): +15
+ OI + Funding combo favorable: +10
- RSI > 70: -20
- Higher TF conflict: -25
- Funding extreme (дорого держать): -20
- BTC correlation penalty (high + conflict): -10
```

## Signal Expiry
```
expires_at = min(created_at + 4h, 18:00 Almaty)
```
- Сигнал в 10:00 → истекает в 14:00
- Сигнал в 16:30 → истекает в 18:00 (не 20:30!)
- Сигналы после 18:00 не создаются (quiet mode)

## RabbitMQ Events

**Published:**
- `signal.created` → telegram-bot, api-gateway (via DB)
- `trigger.resolve` → signal-tracker
- `morning.briefing` → telegram-bot

**Consumed:**
- `trigger.scan` — ручной запуск скана
- `mode.changed` — ручное переключение режима

## Configuration

```python
SCAN_INTERVAL_MINUTES = 15          # Частота скана
RESOLVE_INTERVAL_MINUTES = 30       # Частота триггера резолюции
SIGNAL_TRACKING_WINDOW_HOURS = 4    # Жизнь сигнала (но capped до 18:00)
MIN_CONFIDENCE = 60.0               # Минимальный confidence
PRIMARY_TIMEFRAME = "15m"           # Основной таймфрейм
HIGHER_TIMEFRAMES = ["1h", "4h"]    # Подтверждение тренда

# Trading session
TRADING_SESSION_START = "09:00"     # UTC+5 (Almaty)
TRADING_SESSION_END = "18:00"       # UTC+5 (Almaty)
TRADING_TIMEZONE = "Asia/Almaty"

# Scoring bonuses
MARKET_STRUCTURE_BONUS = 10.0
LIQUIDATION_WASHOUT_BONUS = 15.0
OI_FUNDING_COMBO_BONUS = 10.0
BTC_CORRELATION_PENALTY = 10.0
```

## Dependencies

- APScheduler (async scheduler)
- pandas, pandas-ta (technical analysis)
- scipy (argrelextrema для swing points)
- trading-shared
