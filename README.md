# Binance Futures Trading Bot

Трейдинг-бот для Binance Futures с продвинутым техническим анализом, мульти-таймфреймом, funding rate, ликвидациями и market structure. Работает в терминале, с WebSocket real-time данными и Telegram-уведомлениями.

## Возможности

- Технический анализ: RSI, MACD, EMA 20/50/200, Bollinger Bands, ATR, свечные паттерны
- Мульти-таймфрейм: проверка сигналов через 1H/4H тренды (alignment +15, conflict -25)
- Funding Rate: учет в расчете confidence
- BTC-корреляция: проверка соответствия сигнала тренду BTC
- Open Interest
- Liquidation Heatmap
- Market Structure: BOS и CHoCH
- Новости: Google News RSS + VADER sentiment
- Трекинг всех сигналов с резолюцией истекших
- Бэктестер
- Telegram-бот с уведомлениями и управлением (approve/reject через кнопки)
- Daemon с планировщиком: автоматический scan и resolve
- WebSocket real-time
- DRY_RUN режим

## Архитектура

```
binance_bot/
├── __main__.py              # Точка входа
├── daemon.py                # Daemon: APScheduler + Telegram (24/7)
├── core/
│   ├── config.py            # Конфигурация (.env)
│   ├── database.py          # SQLAlchemy: TradeSignal, ExecutedTrade, SignalOutcome, MarketContext
│   ├── exchange_client.py   # Binance REST API + WebSocket helper
│   └── logger.py            # Structured logging
├── analyzer/
│   ├── technical_analysis.py   # Индикаторы + Market Structure (BOS/CHoCH)
│   ├── signal_generator.py      # Генерация сигналов со всеми фильтрами
│   ├── signal_tracker.py        # Резолюция просроченных сигналов
│   ├── backtester.py            # Историческая валидация
│   └── news_analyzer.py         # VADER + Google News
├── trading/
│   ├── order_manager.py      # Исполнение ордеров
│   └── position_manager.py   # Мониторинг позиций
├── cli/
│   └── main.py               # Все команды
├── telegram_bot.py          # Telegram-бот: уведомления, команды, кнопки
└── websocket_client.py      # WebSocket real-time
```

## Взаимодействие компонентов

### CLI-приложение

Одноразовые команды из терминала. Каждая команда запускается отдельным процессом, работает и завершается.

```
┌────────────────┐   scan/approve/    ┌──────────────────┐   REST    ┌───────────┐
│  User terminal │──────────────────▶ │  binance_bot     │──────────▶│  Binance  │
│                │                    │  (SignalGenerator│           │  Futures  │
│  python -m     │◀────────────────── │   OrderManager,  │◀──────────│           │
│  binance_bot X │  таблицы/результат │   SignalTracker) │  данные   │           │
└────────────────┘                    └────────┬─────────┘           └───────────┘
                                              │
                                              ▼
                                       ┌──────────────┐
                                       │    SQLite    │
                                       └──────────────┘
```

Поток данных:
1. **User → SignalGenerator**: `scan` — анализ рынка, сигналы в БД
2. **User → OrderManager**: `approve ID` / `close SYMBOL` — ордера
3. **User → SignalTracker**: `resolve` / `missed` / `stats` — аналитика
4. **User → Backtester**: `backtest SYMBOL` — историческая валидация
5. **User → WebSocketClient**: `websocket start` — real-time цены

### Daemon (отдельный процесс)

`python -m binance_bot daemon` — постоянно работающий процесс, запускается отдельно от CLI. Внутри крутятся APScheduler (автоматический scan/resolve) и Telegram-бот (уведомления и управление).

```
                daemon (один процесс, работает постоянно)
┌───────────────────────────────────────────────────────────────────────────┐
│                                                                           │
│  ┌─────────────────────┐        ┌─────────────────────────────┐          │
│  │  APScheduler        │        │  Telegram Bot (polling)     │          │
│  │  (фоновые потоки)   │        │  (asyncio event loop)       │          │
│  │                     │        │                             │          │
│  │  scan каждые 15м ───┼──┐     │  /report /pending /approved │          │
│  │  resolve каждые 30м─┼──┤     │  /rejected /missed /status  │          │
│  └─────────────────────┘  │     │                             │          │
│                           │     │  [✅ Approve] [❌ Reject]    │          │
│                           ▼     │  (inline-кнопки)            │          │
│                    ┌──────────────┐      ▲                      │          │
│                    │ SignalGenerator│◀────┼─── команды юзера ───┼──────────┤
│                    │ • tech        │      │   из Telegram       │          │
│                    │ • multi-TF    │      │                     │          │
│                    │ • funding/OI  │      │                     │          │
│                    │ • BOS/CHoCH   │      │                     │          │
│                    │ • news        │      │                     │          │
│                    └──────┬───────┘      │                     │          │
│                           │ REST API     │                     │          │
│                           │ (klines,     │                     │          │
│                           │  funding,    │                     │          │
│                           │  OI, liqs)   │                     │          │
│                           ▼              │                     │          │
│                    ┌──────────────┐      │                     │          │
│                    │ Binance REST │      │                     │          │
│                    │   Futures    │      │                     │          │
│                    └──────────────┘      │                     │          │
│                                          │                     │          │
│                    ┌──────────────┐      │                     │          │
│                    │    SQLite    │◀─────┼─── все команды      │          │
│                    │ trade_signals│      │   читают/пишут БД   │          │
│                    │ outcomes     │      │                     │          │
│                    │ contexts     │      │                     │          │
│                    │ executed     │      │                     │          │
│                    └──────┬───────┘      │                     │          │
│                           │             │                     │          │
│                    ┌──────▼───────┐      │                     │          │
│                    │ OrderManager │◀─────┼─── approve → entry  │          │
│                    │ (entry+SL+TP)│      │   + SL + TP ордера  │          │
│                    └──────┬───────┘      │                     │          │
│                           │             │                     │          │
│                           ▼             │                     │          │
│                    ┌──────────────┐      │                     │          │
│                    │ Binance REST │      │                     │          │
│                    │  (ордера)    │      │                     │          │
│                    └──────────────┘      │                     │          │
│                                          │                     │          │
│  notify_signal_sync() ──▶ run_coroutine_threadsafe ──▶ send_message        │
│  (из scheduler-потока)              │                                     │
│                                     └───────▶ уведомление + кнопки юзеру   │
└───────────────────────────────────────────────────────────────────────────┘
```

Поток данных:
1. **APScheduler → SignalGenerator**: каждые `SCAN_INTERVAL_MINUTES` запускается `scan_market()`
2. **SignalGenerator → Binance REST**: klines (15m/1H/4H), funding, OI, ликвидации
3. **SignalGenerator → SQLite**: сигнал + market context
4. **SignalGenerator → Telegram** (`run_coroutine_threadsafe`): карточка сигнала с кнопками
5. **User → Telegram → OrderManager**: нажатие Approve исполняет entry + SL + TP (в executor, не блокирует loop)
6. **APScheduler → SignalTracker**: каждые `RESOLVE_INTERVAL_MINUTES` резолюция истёкших сигналов → сводка в Telegram
7. **User → Telegram → БД**: /report /pending /approved /rejected /missed читают статистику

Если daemon не запущен, Telegram-уведомления не шлются — CLI работает как раньше.

### Где запускать daemon

Daemon должен работать 24/7. Варианты:
- **VPS / Linux-сервер**: systemd unit, автозапуск при ребуте
- **Локальная машина, которая не выключается**: запуск в tmux/screen или launchd (macOS)
- Binance-ордера SL/TP висят на бирже даже если daemon упал — позиции защищены, но новые сигналы не приходят

### Результат бэктеста (пример, BTCUSDT 14 дней)

| Метрика | Значение |
|---------|----------|
| Всего сигналов | 38 |
| TP Hits | 9 (23.7%) |
| SL Hits | 13 (34.2%) |
| Neutral | 16 (42.1%) |
| Profit Factor | 2.60 |
| Средняя прибыль | +1.29% |
| Средний убыток | -0.34% |

Profit Factor 2.60 означает: на каждый $1 убытка приходится $2.60 прибыли, несмотря на win rate 23.7% (работает R:R 1:2).

## Установка

```bash
# 1. Клонировать
cd binance-bot

# 2. Создать окружение
python3 -m venv venv
source venv/bin/activate  # macOS/Linux

# 3. Установить
venv/bin/pip install -r requirements.txt

# 4. Настроить .env
cp .env.example .env
# Отредактировать:
# BINANCE_API_KEY=xxx
# BINANCE_API_SECRET=xxx
# DRY_RUN=true  # бумажная торговля

# 5. Инициализация
python -m binance_bot init
```

## Использование

### Сканирование рынка

```bash
# Базовое сканирование (15м + 1H/4H + funding + OI + ликвидации + structure)
python -m binance_bot scan

# Просмотр сигналов
python -m binance_bot signals
```

### Управление сигналами

```bash
# Апрув и исполнение
python -m binance_bot approve 1

# Отклонение
python -m binance_bot reject 1
```

### Управление позициями

```bash
# Открытые позиции
python -m binance_bot positions

# Закрытие
python -m binance_bot close BTCUSDT

# История
python -m binance_bot history
```

### Аналитика

```bash
# Резолюция истёкших сигналов (определяет TP/SL/neutral)
python -m binance_bot resolve

# Упущенные сигналы (сколько потеряли на reject)
python -m binance_bot missed

# Полная статистика
python -m binance_bot stats
```

### Бэктест

```bash
# Проверить стратегию на истории
python -m binance_bot backtest BTCUSDT --days 30 --timeframe 15m
python -m binance_bot backtest ETHUSDT --days 14
```

### WebSocket (real-time)

```bash
# Запуск WebSocket для real-time цен
python -m binance_bot websocket start BTCUSDT,ETHUSDT,SOLUSDT

# Статус
python -m binance_bot websocket status

# Остановка
python -m binance_bot websocket stop
```

### Telegram

```bash
# Добавить в .env:
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=xxx
TELEGRAM_CHAT_ID=xxx

# Бот автоматически шлёт уведомления при сканировании
```

Команды в Telegram:

| Команда | Описание |
|---------|----------|
| `/status` | Статус аккаунта (баланс) |
| `/signals` | Список ожидающих сигналов |
| `/pending` | Ожидающие сигналы с кнопками Approve/Reject |
| `/positions` | Открытые позиции |
| `/report` | Общая сводка: счётчики по статусам + точность сигналов + упущенная прибыль |
| `/approved` | Последние 10 approved/executed сигналов с P&L |
| `/rejected` | Последние 10 отклонённых сигналов с их результатом (TP/SL/neutral) |
| `/missed` | Упущенные прибыльные сигналы + суммарная упущенная прибыль |

Уведомление о новом сигнале содержит: entry/SL/TP, confidence, R:R, higher TF, funding, market structure (BOS/CHoCH), OI, ликвидации, новости — и кнопки Approve/Reject. Approve исполняет ордер.

### Daemon (автоматический режим)

```bash
# Запуск daemon: планировщик + Telegram-бот
python -m binance_bot daemon

# Интервалы настраиваются в .env:
SCAN_INTERVAL_MINUTES=15     # авто-scan каждые 15 минут
RESOLVE_INTERVAL_MINUTES=30  # авто-resolve каждые 30 минут
```

Daemon автоматически:
- Запускает `scan` каждые 15 минут, новые сигналы приходят в Telegram
- Запускает `resolve` каждые 30 минут, присылает сводку результатов
- Работает до Ctrl+C (чистое завершение)
- Работает без Telegram, если токен не настроен (только scheduler)

## Алгоритм генерации сигналов

```
┌─────────────────────────────────────────────────────────────────┐
│ 15м timeframe анализ (RSI, MACD, EMA, BB, паттерны)           │
│ Technical Score: 0-100                                          │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ Higher TF Filter (1H/4H)                                       │
│ • Aligned: +15 confidence                                       │
│ • Conflict: −25 confidence (skip if <60)                       │
│ • Sideways: −5 confidence                                       │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ Funding Rate Filter                                             │
│ • Funding > 0.01% + LONG: −10 (лонги переплачивают)           │
│ • Funding < −0.01% + LONG: +10 (шорты переплачивают)          │
│ • Extreme (>0.05%): ×2                                          │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ BTC-корреляция                                                  │
│ • LONG при BTC downtrend: −5                                    │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ Market Structure (BOS/CHoCH)                                    │
│ • BOS aligned: +8 (подтверждение тренда)                       │
│ • CHoCH против: −15 (предупреждение разворота)                 │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ Liquidations                                                    │
│ • High long liqs + LONG: +5 (flush закончился)                 │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│ News (VADER)                                                    │
│ • Sentiment < −0.5: блок сигнала                               │
│ • Positive: +5 to +15                                        │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
                    Confidence ≥ 60 → Сохранить сигнал
```

## Ключевые настройки (.env)

```env
# API
BINANCE_API_KEY=xxx
BINANCE_API_SECRET=xxx
BINANCE_TESTNET=false
DRY_RUN=true

# Risk
RISK_PER_TRADE=0.02
LEVERAGE=3
MAX_POSITIONS=5

# Analysis
TIMEFRAME=15m
MIN_VOLUME_24H=1000000

# Multi-TF
HIGHER_TF_ALIGNMENT_BOOST=15
HIGHER_TF_CONFLICT_PENALTY=25

# Funding
FUNDING_THRESHOLD=0.0001
FUNDING_EXTREME_THRESHOLD=0.0005

# Signal Tracking
SIGNAL_TRACKING_WINDOW_HOURS=4

# Daemon / Scheduler
SCAN_INTERVAL_MINUTES=15
RESOLVE_INTERVAL_MINUTES=30

# Telegram
TELEGRAM_ENABLED=false
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

## Безопасность

1. **DRY_RUN=true** по умолчанию — никаких реальных ордеров без осознанного переключения
2. API-ключи в `.env`, не в git
3. Рекомендуется IP whitelist на ключах Binance
4. Отключить вывод средств на API-ключе

## Лицензия

MIT — используй на свой страх и риск. Трейдинг связан с риском потери средств.
