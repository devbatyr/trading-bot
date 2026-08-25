# Binance Futures Trading Bot (CLI)

Трейдинг-бот для Binance Futures. Работает в терминале: сканирует рынок, генерирует сигналы на основе технического анализа, ждёт твоего апрува, исполняет сделки с SL/TP.

## Статус

| Компонент | Статус |
|-----------|--------|
| Подключение Binance Futures API | ✅ |
| Технический анализ (RSI, MACD, EMA, Bollinger, ATR) | ✅ |
| Сканирование рынка и генерация сигналов | ✅ |
| Фильтр по объёму 24ч (защита от малоликвидных тикеров) | ✅ |
| Новости Google News RSS + VADER (сентимент, без AI, бесплатно) | ✅ |
| Система апрува (pending → approved → executed) | ✅ |
| Исполнение ордеров (Market entry + SL + TP) | ✅ |
| Отслеживание позиций и P&L | ✅ |
| DRY_RUN режим (бумажная торговля) | ✅ |

## Установка

```bash
# 1. Клонировать и войти в папку
cd binance-bot

# 2. Создать окружение
python3 -m venv venv
source venv/bin/activate  # macOS/Linux
# venv\Scripts\activate   # Windows

# 3. Установить зависимости
venv/bin/pip install -r requirements.txt

# 4. Настроить API ключи
cp .env.example .env
# Отредактировать .env, добавить:
# BINANCE_API_KEY=your_key
# BINANCE_API_SECRET=your_secret

# 5. Проверить подключение
python scripts/verify_connection.py

# 6. Инициализировать базу данных
python -m binance_bot init
```

### Как работают новости (без AI, бесплатно)

Бот тянет заголовки из **Google News RSS** по монете (например "Bitcoin"),
потом скорит каждый заголовок локальным словарём **VADER** (~7500 слов,
работает офлайн). VADER выдаёт compound от −1 (негатив) до +1 (позитив).

| Средний compound | Эффект |
|------------------|--------|
| ≤ −0.50 | ❌ Сигнал отменяется |
| ≤ −0.20 | ⚠️ Confidence −10% |
| ≥ +0.50 | 📈 Confidence +15% |
| ≥ +0.20 | Confidence +5% |
| между −0.20 и +0.20 | Без изменений |

## Использование

### Главная команда (рекомендуется)

```bash
python -m binance_bot [команда]
```

### Доступные команды

```bash
# Сканировать рынок и создать сигналы
python -m binance_bot scan

# Посмотреть сигналы на апруве
python -m binance_bot signals

# Апрувнуть сигнал и исполнить сделку
python -m binance_bot approve 1

# Отклонить сигнал
python -m binance_bot reject 1

# Посмотреть открытые позиции
python -m binance_bot positions

# Закрыть позицию
python -m binance_bot close BTCUSDT

# История сделок и статистика
python -m binance_bot history

# Статус аккаунта
python -m binance_bot status

# Текущая конфигурация
python -m binance_bot config
```

## Сценарии использования

### Сценарий 1: Первая сделка

```bash
# Шаг 1: Сканируем рынок (20 тикеров)
$ python -m binance_bot scan

Scanning market...
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Symbol  │ Dir    │ Conf   │ Entry       │ SL          │ TP
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
VETUSDT │ LONG   │ 100.0% │ $0.01       │ $0.01       │ $0.01
UNIUSDT │ LONG   │ 94.8%  │ $4.39       │ $4.30       │ $4.57
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✓ 2 signals saved to database

# Шаг 2: Смотрим сигналы
$ python -m binance_bot signals

ID │ Symbol  │ Dir  │ Conf   │ Entry │ TP/SL
───┼─────────┼──────┼────────┼───────┼───────
1  │ VETUSDT │ LONG │ 100.0% │ $0.01 │ R:2.0
2  │ UNIUSDT │ LONG │ 94.8%  │ $4.39 │ R:2.0

# Шаг 3: Апрувим первый сигнал
$ python -m binance_bot approve 1

╭ Signal #1 ─────────────────╮
│ VETUSDT | LONG             │
│ Entry: $0.01               │
│ SL: $0.01 (-1.7%)          │
│ TP: $0.01 (3.4%)           │
│ Confidence: 100.0%         │
╰────────────────────────────╯
Execute this trade? [y/N]: y

✓ Trade executed #2
  Symbol: VETUSDT
  Entry: $0.01
  Size: 2029625.616749

# Шаг 4: Проверяем позицию
$ python -m binance_bot positions

ID │ Symbol  │ Dir  │ Entry │ Current │ P&L    │ SL / TP
───┼─────────┼──────┼───────┼─────────┼────────┼─────────
2  │ VETUSDT │ LONG │ $0.01 │ $0.01   │ -0.36% │ $0/$0

# Шаг 5: Закрываем позицию (или ждём TP/SL)
$ python -m binance_bot close VETUSDT

✓ Position closed
  Exit: $0.01
  P&L: +0.00 USDT
```

### Сценарий 2: CLI в цикле

```bash
# Alias для удобства
alias trader="python -m binance_bot"

# Рабочий флоу
trader scan      # ищем сетапы
trader signals   # смотрим что нашлось
trader approve 1  # апрувим лучший
trader positions  # мониторим
trader history    # смотрим стату
```

## Ключевые настройки (.env)

| Переменная | Default | Описание |
|------------|---------|----------|
| `BINANCE_API_KEY` | — | Ключ Binance (права Futures) |
| `BINANCE_API_SECRET` | — | Секрет Binance |
| `BINANCE_TESTNET` | `false` | true — тестовая сеть Binance |
| `BINANCE_FUTURES` | `true` | Фьючерсы вместо спота |
| `DRY_RUN` | `true` | Бумажная торговля (не отправляет реальные ордера) |
| `PAPER_BALANCE` | `10000` | Виртуальный баланс для DRY_RUN |
| `RISK_PER_TRADE` | `0.02` | Риск на сделку (2% от портфеля) |
| `LEVERAGE` | `3` | Плечо фьючерсов |
| `MAX_POSITIONS` | `5` | Макс одновременных позиций |
| `TRADING_MODE` | `APPROVAL` | Только APPROVAL (всегда спрашивает разрешение) |
| `DEFAULT_STOP_LOSS` | `0.05` | Стоп-лосс по умолчанию (5%) |
| `DEFAULT_TAKE_PROFIT` | `0.10` | Тейк-профит по умолчанию (10%) |
| `TIMEFRAME` | `15m` | Таймфрейм анализа |
| `MIN_VOLUME_24H` | `1000000` | Мин. объём 24ч ($) — фильтр ликвидности |
| `NEWS_ENABLED` | `true` | Включить проверку новостей (RSS + VADER) |

## Архитектура

```
binance_bot/
├── __main__.py              # Точка входа: python -m binance_bot
├── core/
│   ├── config.py            # Чтение .env
│   ├── database.py          # SQLite + SQLAlchemy модели
│   ├── exchange_client.py   # Binance API wrapper
│   └── logger.py            # Логирование
├── analyzer/
│   ├── technical_analysis.py   # Индикаторы (pandas-ta)
│   ├── signal_generator.py      # Скоринг + генерация сигналов
│   └── news_analyzer.py         # Google News RSS + VADER (без AI)
├── trading/
│   ├── order_manager.py      # Размер позиции, SL/TP расчёт
│   └── position_manager.py   # Мониторинг позиций
└── cli/
    └── main.py               # Команды терминала (typer)
```

## Поток данных

```
┌─────────────┐
│   User      │─── python -m binance_bot scan ───┐
└─────────────┘                                  ▼
                                          ┌──────────────┐
                                          │ Фильтр объёма│
                                          │ 24h < $1M →  │
                                          │ skip symbol  │
                                          └──────┬───────┘
                                                 ▼
                                          ┌──────────────┐
                                          │ SignalGenerator
                                          │ • Technical: RSI/MACD/EMA/BB
                                          │ • Score: confidence 0-100
                                          │ • Filter: confidence ≥ 60
                                          └──────┬───────┘
                                                 ▼
                                          ┌──────────────┐
                                          │ NewsAnalyzer │
                                          │ • Google News RSS
                                          │ • VADER скоринг
                                          │ • Негатив → блок
                                          │ • Позитив → +conf
                                          └──────┬───────┘
                                                 ▼
                                          ┌──────────────┐
                                          │   SQLite     │
                                          │ trade_signals│
                                          │ (pending)    │
                                          └──────┬───────┘
                                                 ▼
┌─────────────┐                           ┌──────────────┐
│ User        │── approve 1 ─────────────▶│ OrderManager │
└─────────────┘                           │ • Entry: MARKET
                                          │ • SL: STOP_MARKET
                                          │ • TP: TAKE_PROFIT
                                          └──────┬───────┘
                                                 ▼
                                          ┌──────────────┐
                                          │ Position     │
                                          │ (monitoring) │
                                          └──────┬───────┘
                                                 ▼
                                          ┌──────────────┐
                                          │ TradeHistory │
                                          │ (closed)     │
                                          └──────────────┘
```

## Безопасность

1. `.env` в `.gitignore` — ключи не попадут в git
2. `DRY_RUN=true` по умолчанию — до осознанного переключения
3. Рекомендуется IP whitelist на ключах Binance
4. Отключить вывод средств на API-ключе (только trading)

## Roadmap

- [ ] **MCP Server** — подключить бота как MCP-инструмент для Claude Code:
  бот исполняет (`scan`, `approve`, `close`), Claude Code анализирует и советует,
  пользователь подтверждает
- [ ] Telegram-уведомления о новых сигналах
- [ ] Бэктестинг стратегии на исторических данных
- [ ] Трейлинг-стоп для открытых позиций

## Лицензия

MIT — используй на свой страх и риск. Трейдинг связан с риском потери средств.
