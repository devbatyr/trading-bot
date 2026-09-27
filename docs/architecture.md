# Архитектура платформы

## Общий обзор

Платформа представляет собой событийно-ориентированную (Event-Driven) микросервисную систему, работающую в K3s-кластере. Взаимодействие между сервисами разделено на асинхронную шину сообщений RabbitMQ (AMQP Topic Exchange) и синхронный REST API (FastAPI) с кэшированием в Redis и персистентным хранилищем в PostgreSQL.

```
┌────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                           K3s Cluster                                                  │
│                                                                                                        │
│  ┌──────────────┐     ┌──────────────┐      ┌────────────────────────────────────────────────────────┐ │
│  │  api-gateway │     │ telegram-bot │      │                    signal-generator                    │ │
│  │  (REST API / │     │ (Dashboard v2│      │  ┌──────────────────┐ ┌───────────────┐ ┌────────────┐ │ │
│  │   Backtest)  │     │  & Controls) │      │  │ Multi-Scoring TA │ │ LightGBM Pref │ │Auto-Calibr.│ │ │
│  └──────┬───────┘     └──────┬───────┘      │  └──────────────────┘ └───────────────┘ └────────────┘ │ │
│         │                    │              └───────────────────────────┬────────────────────────────┘ │
│         │                    │                                          │                              │
│         │                    │                                   signal.raw (AMQP)                     │
│         │                    │                                          │                              │
│         │                    │                               ┌──────────▼──────────┐                   │
│         │                    │                               │      llm-filter     │                   │
│         │                    │                               │ (Ollama + News + FG)│                   │
│         │                    │                               └──────────┬──────────┘                   │
│         │                    │                                          │                              │
│         │                    │                                  signal.created (AMQP)                  │
│         │                    │                                          │                              │
│         │             ┌──────▼──────────────────────────────────────────▼────────┐                     │
│         │             │                   RabbitMQ (Exchange: trading)           │◀── host:5672        │
│         │             └──────┬───────────────────────────────┬───────────────────┘                     │
│         │                    │                               │                                         │
│         │                    │                               │                                         │
│         │             ┌──────▼──────────┐             ┌──────▼──────────┐    ┌──────────────────────┐  │
│         │             │  order-executor │             │ signal-tracker  │    │  websocket-service   │  │
│         │             │(Smart Pos / Risk│             │(Outcome Feedback│    │ (Real-time Binance)  │  │
│         │             └──────┬──────────┘             └──────┬──────────┘    └──────────┬───────────┘  │
│         │                    │                               │                          │              │
│         └───────────┬────────┴───────────────────────────────┴──────────────────────────┘              │
│                     │                                                                                  │
│                     │                     ┌───────────────────────────────────┐                        │
│                     │                     │        Observability Stack        │                        │
│                     │                     │  Prometheus (9090) ──► Scrapes    │                        │
│                     │                     │  Grafana (3000) ──► 4 Dashboards  │                        │
│                     │                     └───────────────────────────────────┘                        │
└─────────────────────┼──────────────────────────────────────────────────────────────────────────────────┘
                      │
        ┌─────────────┴────────────┐             ┌───────────────────────────┐
        ▼                          ▼             ▼                           ▼
┌───────────────┐          ┌───────────────┐   ┌───────────────────────────┐ ┌───────────────────────────┐
│  PostgreSQL   │◀ host    │     Redis     │   │   Binance Futures API     │ │ LLM Server (AMD 5600)   │
│(Signals/Trades│ :5432    │(Price Cache,  │   │(REST / WebSocket Streams) │ │ Ollama (qwen3.5:9b)     │
│ TraderActions)│          │ Watchlist,    │   └───────────────────────────┘ │ http://llm-server:11434   │
└───────────────┘          │ Settings, DD) │                                 └───────────────────────────┘
                           └───────────────┘
```

---

## Микросервисы

| Сервис | Назначение | Порт приложения | Порт метрик | Масштабирование |
|--------|------------|-----------------|-------------|-----------------|
| `api-gateway` | REST API, бэктест движок, управление сессиями, статистика | 8000 | 8000 (`/metrics`) | 2+ реплики |
| `signal-generator` | Сканирование рынка (Top-30 пар), расчет технических индикаторов, свечные паттерны, модель предпочтений LightGBM, автокалибровка весов | — | 8011 | 1 реплика |
| `llm-filter` | Обогащение сигналов через локальную LLM (`qwen3.5:9b`), новостной фон CryptoPanic, индекс Fear & Greed, грейдирование A/B/C, Fallback Bypass | — | 8015 | 1–2 реплики |
| `order-executor` | Умное исполнение ордеров (TP1 1:1, Breakeven, TP2 1:2, Trailing Stop ATR, Time-based exit), портфельный риск-менеджмент (лимиты, корреляция, DD) | — | 8012 | 1–2 реплики |
| `signal-tracker` | Определение исходов сигналов (TP/SL/Neutral), матрица классификации исходов (Outcome-Based Feedback Loop) | — | 8013 | 1 реплика |
| `telegram-bot` | Интерактивный Telegram Dashboard v2, нативное меню, сбор причин отклонения/закрытия, графики matplotlib, ценовые алерты | — | 8014 | 1 реплика |
| `websocket-service` | Трансляция live-тикера Binance Futures в Redis (TTL 60 сек) | 8001 | — | 1 реплика |
| `prometheus` | Сбор метрик со всех 6 сервисов платформы | 9090 | — | 1 реплика |
| `grafana` | Визуализация метрик на 4 преднастроенных дашбордах | 3000 | — | 1 реплика |

---

## Торговые сессии и управление рисками

### Режим ACTIVE (09:00–18:00 UTC+5, Алматы)
- Сканирование рынка выполняется каждые 15 минут.
- Сгенерированные сигналы публикуются в очередь `signal.raw` и поступают на валидацию в `llm-filter`.
- Прошедшие фильтрацию сигналы (Grade A/B) публикуются в `signal.created` и отправляются пользователю в Telegram с интерактивными кнопками.
- Все сигналы имеют ограниченный срок действия (`expires_at`), не превышающий 18:00 текущего дня.

### Режим QUIET (18:00–09:00 Алматы)
- Сканер не отправляет алерты в Telegram, чтобы не беспокоить трейдера в нерабочее время.
- Сканер продолжает по расписанию собирать снимки рынка (OI, фандинг, ликвидации, структуру) для ночного кэша.
- Собранные данные агрегируются для утреннего брифинга (**Morning Briefing** в 08:30).

### Автоматические защитные ограничения
- **Daily Loss Limit (-3%):** при достижении суммарной дневной просадки `-3%` платформа автоматически переключается в режим `QUIET`.
- **Emergency Kill Switch (-5%):** при просадке `-5%` полностью блокируется возможность открытия позиций до ручного сброса администратором.
- **Корреляционный фильтр:** запрещено одновременное открытие более 2 однонаправленных позиций по коррелирующим активам.

### Ручное переключение
- Через Telegram: `/mode quiet [hours]` или `/mode active`.
- Через REST API: `POST /api/v1/mode {"mode": "quiet", "until": "..."}`.
- Переопределение сохраняется в таблице `system_state` PostgreSQL и сохраняется при перезапусках подов.

---

## Схема взаимодействия и событий (RabbitMQ Event Flow)

Все события наследуются от `BaseEvent` (`event_id`, `event_type`, `timestamp`, `version`).

```
                              [Сканирование рынка]
                                       │
                                signal-generator
                                       │
                                (signal.raw)
                                       │
                                   llm-filter
                            ┌──────────┴──────────┐
                     (LLM Score >= 5)      (LLM Score < 5 или C-Grade)
                            │                             │
                     (signal.created)            (signal.rejected/log)
                            │
                       telegram-bot
             ┌──────────────┴──────────────┐
     [Клик Approve]                 [Клик Reject + Выбор причины]
             │                                     │
      (signal.approved)                    (signal.rejected)
             │                                     │
       order-executor                       (trader_actions в БД)
             │
      (trade.executed)
             │
        telegram-bot (Уведомление об открытии)
             │
    [Smart Position Manager]
    ├── TP1 hit (50%) ──► Перенос SL в безубыток
    ├── TP2 hit (30%) ──► Фиксация
    ├── Runner (20%)  ──► Trailing Stop ATR(14)
    └── Time-based    ──► Закрытие при отсутствии движения > 2ч
             │
       (trade.closed) ──► telegram-bot
```

### Дополнительные сервисные события:
- `trigger.scan` (api-gateway / telegram-bot) ──► `signal-generator` (немедленный скан)
- `position.close_request` (api-gateway / telegram-bot) ──► `order-executor` (принудительное закрытие)
- `trigger.resolve` (signal-generator) ──► `signal-tracker` (проверка исходов сигналов)
- `signals.resolved` (signal-tracker) ──► `telegram-bot` (сводка по результатам)
- `morning.briefing` (signal-generator) ──► `telegram-bot` (утренний дайджест с графиком)
- `mode.changed` (api-gateway) ──► `signal-generator` (синхронизация сессионного менеджера)

---

## Хранение данных

### PostgreSQL
1. **`trade_signals`**: история всех сигналов (технические индикаторы, `confidence_score`, `llm_grade`, `llm_analysis`, `rejected_at`, `reject_reason`, `reaction_time_seconds`).
2. **`executed_trades`**: исполненные ордера и позиции (размер, цены входа/выхода, PnL, `manually_closed`, `close_reason`, `closed_by_user_id`).
3. **`trader_actions`**: подробный журнал всех действий трейдера (`action_type`, `reject_reason`, `close_reason`, `reaction_time_seconds`, `market_snapshot` JSONB, `pnl_at_action`). Используется для обучения моделей ML.
4. **`signal_outcomes`**: расчетные результаты сигналов (TP hit, SL hit, Neutral, максимальная просадка и прибыль).
5. **`market_contexts`**: снимок состояния рынка на момент каждого сигнала (BOS/CHOCH, фандинг, ликвидации, OI).
6. **`system_state`**: персистентные настройки системы (режимы работы, оверрайды).

### Redis
- `price:{SYMBOL}` — текущая цена тикера (TTL 60s).
- `llm_cache:{symbol}:{direction}:{round_30m}` — семантический кэш вердиктов LLM.
- `trading:watchlist:set` — приоритетный список монет для сканера.
- `trading:settings:risk_pct` — текущий размер риска (1%, 2%, 3%), управляемый из Telegram.
- `trading:settings:llm_enabled` — флаг активности LLM-фильтрации.
- `trading:settings:min_grade` — минимальный грейд (`A` или `A+B`).
- `trading:settings:min_confidence` — минимальный порог уверенности (например, 77.8%).
- `trading:price_alerts` — список пользовательских ценовых алертов.

---

## Внешние интеграции

| Интеграция | Назначение | Протокол |
|------------|------------|----------|
| **Binance Futures REST** | Получение свечей (Klines), открытого интереса, фандинга, исполнение ордеров | HTTPS REST (ccxt / aiohttp) |
| **Binance Futures WS** | Поток реальных тикеров котировок | WSS (`fstream.binance.com`) |
| **Ollama LLM Server** | Локальный инференс `qwen3.5:9b` (AMD Ryzen 5 5600, 12GB VRAM) | HTTP REST (`:11434`) |
| **CryptoPanic API** | Новостной фон и сентимент по монетам | HTTPS REST |
| **Alternative.me** | Индекс страха и жадности (Crypto Fear & Greed Index) | HTTPS REST |
| **Telegram Bot API** | Интерактивное управление, карточки сигналов, фото-графики | HTTPS REST Long Polling |

---

## Мониторинг и Observability

1. **Prometheus:** опрашивает каждые 15 секунд внутренние endpoints метрик:
   - `api-gateway:8000/metrics`
   - `signal-generator:8011/metrics`
   - `order-executor:8012/metrics`
   - `signal-tracker:8013/metrics`
   - `telegram-bot:8014/metrics`
   - `llm-filter:8015/metrics`
2. **Grafana (порт 3000):**
   - Дашборд **Trading Performance** — динамика баланса, реализованный PnL, винрейт, просадки.
   - Дашборд **Signal Quality** — распределение уверенности сигналов, соотношение грейдов A/B/C, сходимость технического скоринга и оценки LLM.
   - Дашборд **System Health** — время работы сканера, количество сообщений в очередях RabbitMQ, использование пулов БД.
   - Дашборд **LLM Filter Stats** — задержка ответа Ollama, статистика кэша, процент bypass-срабатываний при недоступности модели.
