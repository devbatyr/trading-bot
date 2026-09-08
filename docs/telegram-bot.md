# Telegram Bot Service

Telegram-интерфейс для уведомлений и управления торговой платформой.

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
├── main.py           # Entry point, RabbitMQ subscriptions
├── bot.py            # Bot implementation (commands + notifications)
└── consumer.py       # RabbitMQ consumer handlers
```

## Команды

Регистрируются при старте через `set_my_commands()` — нативное Telegram-меню
(кнопка `Menu` у поля ввода + выпадающий список при вводе `/`).

| Команда | Описание |
|---------|----------|
| `/start` | Справка и список команд |
| `/status` | 💰 Баланс аккаунта + текущий режим (ACTIVE/QUIET) |
| `/mode` | 🔧 Показать текущий режим |
| `/mode quiet [hours]` | Переключить в тихий режим (опционально на N часов) |
| `/mode active` | Вернуть активный режим |
| `/scan` | 🔍 Запустить сканирование рынка сейчас |
| `/signals` | 📡 Ожидающие сигналы (список) |
| `/pending` | ✅/❌ Сигналы с кнопками Approve/Reject |
| `/positions` | 📈 Все открытые позиции (одно сообщение + кнопки закрытия) |
| `/close <id>` | 🔒 Закрыть позицию по ID |
| `/report` | 📊 Общая сводка и статистика |
| `/approved` | 🟢 Исполненные сделки |
| `/rejected` | 🔴 Отклонённые сигналы |
| `/missed` | 💔 Упущенная прибыль |

## Как выглядит `/positions`

```
📈 Open Positions (5)

#    Symbol     Dir   Entry           PnL%
---------------------------------------------
9    LINKUSDT   L     $12.91      🟢+5.2%
10   BTCUSDT    S     $78686.00   🔴-0.5%
11   ETHUSDT    S     $2498.78    🟢+0.1%
12   XRPUSDT    S     $1.42       🔴-1.6%
13   DOGEUSDT   S     $0.09       🔴-0.6%

🔒 Нажми кнопку с ID позиции для закрытия:
[🔒 #9] [🔒 #10] [🔒 #11]
[🔒 #12] [🔒 #13]
```

Все позиции в **одном сообщении** (HTML-таблица). Кнопки закрытия расположены в ряды по 3 штуки.

## Callbacks

Inline кнопки:
- `approve_{id}` → POST /api/v1/signals/{id}/approve
- `reject_{id}` → POST /api/v1/signals/{id}/reject
- `close_{id}` → POST /api/v1/positions/{id}/close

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
Higher TF: aligned_bullish
Funding: 0.0082%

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

### Morning Briefing
```
☀️ Morning Briefing

📈 BTC: $78,590.90 → $78,590.90 (+0.00%)

🔥 Top Movers:
  🟢 ETHUSDT: +1.23%
  🔴 XRPUSDT: -0.85%

⚡ Funding Spikes:
  SOLUSDT: 15.2% annualized

💥 Liquidations:
  🔴 Longs: $125,000
  🟢 Shorts: $45,000

📐 Market Structure:
  • BTC: bullish structure (BOS)

🎯 Potential Setups:
  🟢 LINKUSDT LONG: bullish structure + RSI 42.0

Good luck today! 🍀
```

## RabbitMQ Events

**Published:** None

**Consumed:**
- `signal.created` → уведомление о новом сигнале
- `trade.executed` → уведомление об исполнении
- `trade.closed` → уведомление о закрытии
- `signals.resolved` → сводка резолюций
- `morning.briefing` → утренний отчёт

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
API_BASE_URL = "http://api-gateway:8000"
```

## Dependencies

- python-telegram-bot >= 20.0
- httpx (HTTP client)
- trading-shared
