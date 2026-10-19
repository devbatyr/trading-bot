# Архитектура платформы

## Общий обзор

Платформа представляет собой событийно-ориентированную (Event-Driven) микросервисную систему, работающую в K3s-кластере. Взаимодействие между сервисами разделено на асинхронную шину сообщений RabbitMQ (AMQP Topic Exchange) и синхронный REST API (FastAPI) с кэшированием в Redis и персистентным хранилищем в PostgreSQL.

```
┌────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                           K3s Cluster                                                  │
│                                                                                                        │
│  ┌──────────────┐     ┌──────────────┐      ┌────────────────────────────────────────────────────────┐ │
│  │  api-gateway │     │ telegram-bot │      │                    signal-generator                    │ │
│  │  (REST API / │     │(уведомления, │      │        ┌──────────────────┐   ┌──────────────┐         │ │
│  │   Backtest)  │     │ /pause /close│      │        │ Multi-Scoring TA │   │ Auto-Calibr. │         │ │
│  └──────┬───────┘     └──────▲───────┘      │        └──────────────────┘   │ (по исходам) │         │ │
│         │                    │              │                               └──────────────┘         │ │
│         │                    │              └───────────────────────────┬────────────────────────────┘ │
│         │                    │                                          │ signal.raw                   │
│         │                    │                               ┌──────────▼──────────┐                   │
│         │                    │                               │     news-filter     │                   │
│         │                    │                               │ (Nimble, Фаза 1)    │                   │
│         │                    │                               └──────────┬──────────┘                   │
│         │                    │                                          │ signal.scored                │
│         │                    │                               ┌──────────▼──────────┐                   │
│         │                    │                               │       selector      │                   │
│         │                    │                               │  (заглушка: все)    │                   │
│         │                    │                               └──────────┬──────────┘                   │
│         │                    │                                          │ signal.selected              │
│         │             ┌──────┴──────────────────────────────────────────▼────────┐                     │
│         │             │                   RabbitMQ (Exchange: trading)           │◀── host:5672        │
│         │             └──────┬───────────────────────────────┬───────────────────┘                     │
│         │                    │                               │                                         │
│         │             ┌──────▼──────────┐             ┌──────▼──────────┐    ┌──────────────────────┐  │
│         │             │  order-executor │             │ signal-tracker  │    │  websocket-service   │  │
│         │             │(Smart Pos / Risk│             │(Outcome Feedback│    │ (Real-time Binance)  │  │
│         │             └──────┬──────────┘             └──────┬──────────┘    └──────────┬───────────┘  │
│         │                    │ trade.executed                │                          │              │
│         └───────────┬────────┴───────────────────────────────┴──────────────────────────┘              │
│                     │                                                                                  │
│                     │                     ┌───────────────────────────────────┐                        │
│                     │                     │        Observability Stack        │                        │
│                     │                     │  Prometheus (9090) ──► Scrapes    │                        │
│                     │                     │  Grafana (3000) ──► 5 Dashboards  │                        │
│                     │                     └───────────────────────────────────┘                        │
└─────────────────────┼──────────────────────────────────────────────────────────────────────────────────┘
                      │
        ┌─────────────┴────────────┐
        ▼                          ▼                          ▼
┌───────────────┐          ┌───────────────┐          ┌───────────────────────────┐
│  PostgreSQL   │◀ host    │     Redis     │          │   Binance Futures API     │
│(Signals/Trades│ :5432    │(Price Cache,  │          │(REST / WebSocket Streams) │
│ TraderActions)│          │ Watchlist,    │          └───────────────────────────┘
└───────────────┘          │ Settings, DD) │
                           └───────────────┘
```

> Человек не принимает решений по сделкам (см. `ROADMAP.md`): `scanner → news-filter → selector → order-executor`.
> Telegram — лента уведомлений и аварийные команды (`/pause`, `/resume`, `/close`). Риск-менеджер в `order-executor`
> остаётся последним фильтром. `news-filter` спрашивает Nimble о новостях (`news_features`, флаг `news_block`; при недоступности
> модели — `{"status":"unavailable"}` и `news_bypassed=true`), `selector` — заглушка (`selector_model_version="stub"`): выбирает всех,
> кроме `news_block`; ранкер — Фаза 3.

---

## Микросервисы

| Сервис | Назначение | Порт приложения | Порт метрик | Масштабирование |
|--------|------------|-----------------|-------------|-----------------|
| `api-gateway` | REST API, бэктест движок, управление сессиями, статистика | 8000 | 8000 (`/metrics`) | 2+ реплики |
| `signal-generator` | Сканирование рынка (Top-30 пар), расчет технических индикаторов, свечные паттерны, автокалибровка порогов по исходам сигналов | — | 8011 | 1 реплика |
| `news-filter` | `signal.raw` → `signal.scored`: типизированные вопросы к Nimble по новостям (CryptoPanic, Fear & Greed, Binance announcements, funding/OI) → `news_features`, `news_block` | — | 8015 | 1 реплика |
| `selector` | `signal.scored` → `signal.selected` / `signal.rejected`. Заглушка: пропускает всех, кроме `news_block`; `size_factor` при `news_bypassed`; `decision_source=auto`, `selector_model_version=stub` | — | 8016 | 1 реплика |
| `order-executor` | Умное исполнение ордеров (TP1 1:1, Breakeven, TP2 1:2, Trailing Stop ATR, Time-based exit), портфельный риск-менеджмент (лимиты, корреляция, DD) | — | 8012 | 1–2 реплики |
| `signal-tracker` | Определение исходов сигналов (TP/SL/Neutral), матрица классификации исходов (Outcome-Based Feedback Loop) | — | 8013 | 1 реплика |
| `telegram-bot` | Уведомления («Открыта сделка», итоги разметки, брифинг), аварийные команды (`/pause`, `/resume`, `/close`), аналитика и графики matplotlib, ценовые алерты. Кнопок Approve/Reject нет | — | 8014 | 1 реплика |
| `websocket-service` | Трансляция live-тикера Binance Futures в Redis (TTL 60 сек) | 8001 | — | 1 реплика |
| `prometheus` | Сбор метрик со всех сервисов платформы | 9090 | — | 1 реплика |
| `grafana` | Визуализация метрик на 5 преднастроенных дашбордах | 3000 | — | 1 реплика |

---

## Торговые сессии и управление рисками

### Режим ACTIVE (09:00–18:00 UTC+5, Алматы)
- Сканирование рынка выполняется каждые 15 минут.
- Все кандидаты скана (общий `scan_id`) публикуются в `signal.raw` → `news-filter` → `signal.scored` → `selector` → `signal.selected` → `order-executor`.
- `order-executor` переводит сигнал `PENDING → APPROVED` (`approved_by="auto"`), прогоняет через `risk_manager` и открывает сделку (в `DRY_RUN=true` — симуляция). В Telegram приходит карточка «Открыта сделка».
- Все сигналы имеют ограниченный срок действия (`expires_at`), не превышающий 18:00 текущего дня.

### Режим QUIET (18:00–09:00 Алматы)
- Сканер не публикует сигналы (новые сделки не открываются), чтобы не торговать в нерабочее время. Тот же режим включает `/pause`.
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
                                 (signal.raw)  ── scan_id, технические признаки
                                       │
                                  news-filter   ── news_features, news_bypassed
                                       │
                                (signal.scored)
                                       │
                                   selector     ── selector_score/rank/model_version, size_factor
                                       │
                               (signal.selected) ── decision_source = auto
                                       │
                                order-executor
                          (PENDING → APPROVED, risk_manager)
                                       │
                               (trade.executed)
                                       │
                 telegram-bot (карточка «Открыта сделка», только уведомление)
                                       │
                          [Smart Position Manager]
                          ├── TP1 hit (50%) ──► Перенос SL в безубыток
                          ├── TP2 hit (30%) ──► Фиксация
                          ├── Runner (20%)  ──► Trailing Stop ATR(14)
                          └── Time-based    ──► Закрытие при отсутствии движения > 2ч
                                       │
                               (trade.closed)
```

Аварийный ручной путь (выключен по умолчанию, `MANUAL_OVERRIDE_ENABLED=false`): `POST /api/v1/signals/{id}/approve|reject`
отвечает `403`. При `true` approve публикует `signal.selected` с `decision_source="manual_override"` (тот же путь через
`order-executor` и риск-менеджер), reject пишет `decision_source="manual_override"` и `signal.rejected`.

### Карточки, разметка и датасет (Фаза 2)

`signal-generator` (`analyze_frame`, только закрытые свечи) → `signal.raw` с `card_inputs` и `signal_ts` → `news-filter` (режим `collect`: новости на момент сигнала, `render_card`) → `TradeSignal.card_text`. `signal-tracker` размечает все сигналы по R-multiple (`shared.labeling`). Replay (`python -m signal_generator.replay`) выполняет тот же анализ по истории и кладёт размеченные карточки в `replay_candidates`. `GET /api/v1/dataset/export` отдаёт живые и replay-строки одним JSONL по контракту `docs/training/dataset-contract.md`. Подробности: `docs/training/card-v1-notes.md`.

### Дополнительные сервисные события:
- `trigger.scan` (api-gateway / telegram-bot) ──► `signal-generator` (немедленный скан)
- `position.close_request` (api-gateway / telegram-bot, `/close`) ──► `order-executor` (принудительное закрытие)
- `trigger.resolve` (signal-generator) ──► `signal-tracker` (проверка исходов сигналов)
- `signals.resolved` (signal-tracker) ──► `telegram-bot` (сводка по результатам)
- `morning.briefing` (signal-generator) ──► `telegram-bot` (утренний дайджест с графиком)
- `mode.changed` (api-gateway) ──► `signal-generator` (синхронизация сессионного менеджера)

---

## Хранение данных

### PostgreSQL
1. **`trade_signals`**: история всех сигналов (технические индикаторы, `confidence_score`, `news_features` JSONB, `selector_score`, `selector_rank`, `selector_model_version`, `decision_source` = `auto` / `manual_override`, `rejected_at`, `reject_reason`).
2. **`executed_trades`**: исполненные ордера и позиции (размер, цены входа/выхода, PnL, `manually_closed`, `close_reason`, `closed_by_user_id`).
3. **`trader_actions`**: журнал ручных действий трейдера (`action_type`, `reject_reason`, `close_reason`, `reaction_time_seconds`, `market_snapshot` JSONB, `pnl_at_action`). Только аудит аварийных ручных действий (`/close`, manual override); в обучении и калибровке не участвует.
4. **`signal_outcomes`**: расчетные результаты сигналов (TP hit, SL hit, Neutral, максимальная просадка и прибыль).
5. **`market_contexts`**: снимок состояния рынка на момент каждого сигнала (BOS/CHOCH, фандинг, ликвидации, OI).
6. **`system_state`**: персистентные настройки системы (режимы работы, оверрайды).

### Redis
- `price:{SYMBOL}` — текущая цена тикера (TTL 60s).
- `trading:watchlist:set` — приоритетный список монет для сканера.
- `trading:settings:risk_pct` — текущий размер риска (1%, 2%, 3%), управляемый из Telegram.
- `trading:price_alerts` — список пользовательских ценовых алертов.

---

## Внешние интеграции

| Интеграция | Назначение | Протокол |
|------------|------------|----------|
| **Binance Futures REST** | Получение свечей (Klines), открытого интереса, фандинга, исполнение ордеров | HTTPS REST (ccxt / aiohttp) |
| **Binance Futures WS** | Поток реальных тикеров котировок | WSS (`fstream.binance.com`) |
| **CryptoPanic API** | Новостной фон и сентимент по монетам | HTTPS REST |
| **Alternative.me** | Индекс страха и жадности (Crypto Fear & Greed Index) | HTTPS REST |
| **Telegram Bot API** | Уведомления, аварийные команды, фото-графики | HTTPS REST Long Polling |

---

## Мониторинг и Observability

1. **Prometheus:** опрашивает каждые 15 секунд внутренние endpoints метрик:
   - `api-gateway:8000/metrics`
   - `signal-generator:8011/metrics`
   - `order-executor:8012/metrics`
   - `signal-tracker:8013/metrics`
   - `telegram-bot:8014/metrics`
   - `news-filter:8015/metrics`
   - `selector:8016/metrics`
2. **Grafana (порт 3000):**
   - Дашборд **Trading Performance** — динамика баланса, реализованный PnL, винрейт, просадки.
   - Дашборд **Signal Quality** — распределение уверенности сигналов, распределение по направлению, технический скоринг.
   - Дашборд **System Health** — время работы сканера, количество сообщений в очередях RabbitMQ, использование пулов БД.
   - Дашборд **News Filter** (`news-filter`) — время обработки, число и причины bypass (сейчас bypass = 100%, модель подключается в Фазе 1).
   - Дашборд **Selector** (`selector`) — пустой каркас под метрики Фазы 3.
