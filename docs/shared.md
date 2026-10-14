# Shared Library

Общая библиотека переиспользуемых моделей данных, Pydantic-схем событий, клиентов очередей RabbitMQ, бинарного API Binance и сборщика метрик Prometheus.

---

## Установка в окружение

```bash
cd shared
pip install -e .
```

---

## Архитектура библиотеки

```
shared/src/shared/
├── models/                # SQLAlchemy ORM модели данных
│   ├── signal.py          # TradeSignal
│   ├── trade.py           # ExecutedTrade
│   ├── trader_action.py   # TraderAction (аудит действий трейдера)
│   ├── outcome.py         # SignalOutcome
│   ├── market_context.py  # MarketContext
│   ├── cache.py           # MarketDataCache
│   └── system_state.py    # SystemState
├── events/                # Pydantic схемы сообщений шины RabbitMQ
├── mq/                    # Асинхронный клиент RabbitMQ (aio-pika)
├── metrics.py             # Единый экспортер метрик Prometheus
├── binance_client.py      # Асинхронный клиент Binance Futures REST API
├── config.py              # Парсинг глобальных переменных конфигурации
├── database.py            # Настройка сессий SQLAlchemy и подключений к БД
└── logger.py              # Структурированное логирование
```

---

## Модели базы данных (SQLAlchemy)

### 1. `TraderAction` (`trader_actions`)
Аудит ручных действий пользователя (закрытие позиции, аварийные approve/reject при `MANUAL_OVERRIDE_ENABLED=true`). Не используется для обучения и калибровки — решения о сделках принимает `selector`:
- `id`: BigInteger Primary Key
- `signal_id`: Integer ForeignKey(`trade_signals.id`, nullable=True)
- `trade_id`: Integer ForeignKey(`executed_trades.id`, nullable=True)
- `telegram_user_id`: BigInteger
- `telegram_username`: String(100)
- `action_type`: String(50) (`signal_approved`, `signal_rejected`, `position_closed_manual`, etc.)
- `reaction_time_seconds`: Integer (время между генерацией сигнала и кликом)
- `reject_reason`: String(100) (`weak_setup`, `bad_rr`, `wrong_direction`, `news`, etc.)
- `close_reason`: String(100) (`manual_profit`, `manual_loss`, `cut_risk`, `news`, etc.)
- `comment`: Text
- `market_snapshot`: JSONB (цена, RSI, тренд BTC, funding на момент действия)
- `pnl_at_action`: Float (PnL позиции в момент ручного закрытия)
- `created_at`: Timestamp UTC

### 2. `TradeSignal` (`trade_signals`)
Расширенная модель торгового сигнала:
- Базовые поля: `symbol`, `direction`, `status`, `entry_price`, `stop_loss`, `take_profit`, `confidence_score`.
- Новостные признаки и решение селектора (миграция `004_selector_and_news_features`):
  - `news_features`: JSONB (`{"status": "unavailable"}`, пока модель новостей не подключена)
  - `selector_score`: Float, `selector_rank`: Integer
  - `selector_model_version`: Text (`stub` в Фазе 0)
  - `decision_source`: Text (`auto` / `manual_override`)
- Поля аудита:
  - `rejected_at`: Timestamp
  - `reject_reason`: String(100)
  - `reaction_time_seconds`: Integer

### 3. `ExecutedTrade` (`executed_trades`)
Модель исполненной сделки:
- Базовые поля: `symbol`, `direction`, `status`, `entry_price`, `exit_price`, `pnl`, `leverage`.
- Поля ручного вмешательства:
  - `manually_closed`: Boolean
  - `close_reason`: String(100)
  - `closed_by_user_id`: BigInteger

### 4. Дополнительные модели:
- `SignalOutcome`: расчетный исход сигнала (`tp_hit`, `sl_hit`, `neutral`, `max_profit_pct`, `max_loss_pct`).
- `MarketContext`: снимок рыночных индикаторов на момент генерации сигнала (BOS/CHOCH, открытый интерес, ликвидации).
- `SystemState`: персистентные настройки системы (режим работы, активные оверрайды).

---

## Метрики Observability (`shared.metrics`)

Единый модуль сбора метрик Prometheus:
```python
from shared.metrics import (
    SIGNALS_TOTAL,
    CONFIDENCE_HISTOGRAM,
    REALIZED_PNL_USD,
    SCAN_DURATION_SECONDS,
    NEWS_FILTER_DURATION_SECONDS,
    NEWS_BYPASSED_TOTAL,
    RABBITMQ_QUEUE_MESSAGES,
    ACTIVE_POSITIONS_GAUGE,
    WINRATE_RATIO_GAUGE,
    start_metrics_server
)

# Запуск фонового Prometheus HTTP-сервера
start_metrics_server(port=8011)
```

---

## События RabbitMQ (`shared.events`)

Все события строго типизированы через Pydantic:
- `SignalRawEvent` (`signal.raw`): кандидат технического анализа с `scan_id` (`signal-generator` → `news-filter`).
- `SignalScoredEvent` (`signal.scored`): кандидат + `news_features`, `news_bypassed` (`news-filter` → `selector`).
- `SignalSelectedEvent` (`signal.selected`): решение селектора — `selector_score`, `selector_rank`, `selector_model_version`, `size_factor`, `decision_source` (`selector` → `order-executor`; аварийный ручной путь `api-gateway` публикует его же с `decision_source="manual_override"`).
- `SignalRejectedEvent`: отклонение сигнала с причиной (`rejected_by`: `selector`, `manual_override`).
- `TradeExecutedEvent`: подтверждение открытия позиции.
- `TradeClosedEvent`: факт закрытия позиции с итоговым PnL.
- `ClosePositionCommand`: команда на принудительное закрытие позиции.
- `ModeChangedEvent`: изменение режима сессии (ACTIVE/QUIET).
- `MorningBriefingEvent`: агрегированные данные утреннего брифинга.
- `SignalsResolvedEvent`: результаты резолюции сигналов.

---

## Миграции базы данных (Alembic)

Миграции располагаются в директории `shared/alembic/`:
```bash
# Применение всех миграций
alembic upgrade head

# Создание новой миграции
alembic revision --autogenerate -m "add_new_feature"
```
В K8s миграции применяются автоматически через `initContainer` перед запуском основных подов.
