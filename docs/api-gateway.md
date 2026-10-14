# API Gateway Service

Шлюз REST API для взаимодействия с торговой платформой, запуска аналитических симуляций и управления сессиями.

---

## Запуск сервиса

### Локальная разработка
```bash
cd services/api-gateway
pip install -e .
alembic upgrade head
uvicorn api_gateway.main:app --host 0.0.0.0 --port 8000 --reload
```

### Docker
```bash
docker build -t trading/api-gateway:latest -f services/api-gateway/Dockerfile .
docker run -p 8000:8000 --env-file .env trading/api-gateway:latest
```

---

## Архитектура сервиса

```
services/api-gateway/src/api_gateway/
├── main.py                # Инициализация FastAPI, lifespan, Prometheus metrics
├── config.py              # Конфигурация шлюза
├── deps.py                # Внедрение зависимостей (DB Session)
├── mq.py                  # RabbitMQ асинхронный клиент публикации
├── backtest/
│   └── engine.py          # Побарный симулятор стратегии (Backtest Engine)
└── routers/
    ├── health.py          # Health checks (/health, /ready)
    ├── signals.py         # Управление сигналами (scan, аварийные approve/reject)
    ├── positions.py       # Управление позициями
    ├── mode.py            # Управление режимами (ACTIVE / QUIET)
    ├── stats.py           # Статистика и запуск бэктеста
    └── account.py         # Балансы и настройки аккаунта
```

---

## API Эндпоинты

### 1. Мониторинг и Health
- `GET /health` — проверка работоспособности сервиса.
- `GET /ready` — K8s readiness probe.
- `GET /metrics` — эндпоинт экспорта метрик Prometheus.

### 2. Сигналы (`/api/v1/signals`)
- `GET /api/v1/signals?status=pending&limit=50` — получение списка сигналов.
- `GET /api/v1/signals/{id}` — детальная информация по конкретному сигналу.
- `POST /api/v1/signals/scan` — запуск немедленного сканирования рынка.
- `POST /api/v1/signals/{id}/approve` — **аварийное** ручное подтверждение сигнала. Работает только при `MANUAL_OVERRIDE_ENABLED=true` (по умолчанию `false` → `403`).
  - Пишет `decision_source="manual_override"`, публикует `signal.selected` с тем же `decision_source` (исполнение идёт через риск-менеджер).
  - Сохраняет действие пользователя в `trader_actions`.
- `POST /api/v1/signals/{id}/reject` — **аварийное** отклонение сигнала (тоже `403` без `MANUAL_OVERRIDE_ENABLED=true`, пишет `decision_source="manual_override"`).
  - Принимает тело с причиной (`reject_reason`, `comment`).
  - Сохраняет `TraderAction` с фиксацией времени реакции и состояния рынка.
- `GET /api/v1/signals/counts/by-status` — статистика сигналов по статусам.

### 3. Позиции (`/api/v1/positions`)
- `GET /api/v1/positions/open` — список всех открытых позиций с полями `notional` (полная стоимость) и `margin` (заблокированные средства).
- `GET /api/v1/positions/history?limit=100` — история закрытых сделок.
- `POST /api/v1/positions/{id}/close` — закрытие позиции.
  - Асинхронно отправляет событие `position.close_request` в `order-executor`.
  - Принимает опциональную причину закрытия (`close_reason`).
- `GET /api/v1/positions/summary` — агрегированный PnL и экспозиция.

### 4. Режим работы (`/api/v1/mode`)
- `GET /api/v1/mode` — возвращает текущий режим (`active` или `quiet`).
- `POST /api/v1/mode` — переключение режима:
  ```json
  {
    "mode": "quiet",
    "until": "2026-09-28T18:00:00Z"
  }
  ```
- `POST /api/v1/mode/resume` — снять ручной override и вернуть режим по расписанию; ответ содержит `mode`, `next_session_start` (если сейчас QUIET) и `timezone`.

### 5. Бэктестинг и Аналитика (`/api/v1/stats`)
- `GET /api/v1/stats/summary` — общая финансовая сводка.
- `GET /api/v1/stats/accuracy` — точность сигналов платформы.
- `GET /api/v1/stats/missed?min_profit=1.0` — список упущенных прибыльных сетапов.
- `GET /api/v1/stats/performance/daily?days=30` — дневная доходность.
- `POST /api/v1/stats/backtest` — запуск побарного симулятора:

#### Пример запроса бэктеста:
```bash
curl -X POST http://localhost:8000/api/v1/stats/backtest \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "ETHUSDT",
    "timeframe": "15m",
    "days": 14,
    "initial_balance": 1000.0
  }'
```

#### Пример ответа бэктеста:
```json
{
  "symbol": "ETHUSDT",
  "days": 14,
  "initial_balance": 1000.0,
  "final_balance": 1184.20,
  "total_net_pnl_usd": 184.20,
  "total_return_pct": 18.42,
  "total_trades": 52,
  "winning_trades": 28,
  "losing_trades": 24,
  "win_rate_pct": 53.85,
  "profit_factor": 1.45,
  "max_drawdown_pct": 8.30,
  "sharpe_ratio": 1.82,
  "total_fees_paid": 14.80,
  "equity_curve": [
    {"time": "1727449200000", "balance": 1000.0, "drawdown_pct": 0.0},
    {"time": "1727458200000", "balance": 1025.4, "drawdown_pct": 0.0}
  ],
  "trades": [...]
}
```

---

## Архитектура Backtest Engine

Движок симуляции (`engine.py`):
1. **Загрузка исторических данных:** загружает Klines Binance Futures за указанный интервал дней.
2. **Расчет индикаторов:** строит скользящие средние, полосы Боллинджера, RSI, ATR.
3. **Побарная симуляция (Step-by-step):**
   - На каждом баре рассчитывается скоринг сигнала без заглядывания в будущие бары.
   - При превышении порога уверенности открывается виртуальная позиция.
   - Внутри бара проверяются условия TP1, Breakeven, TP2, Trailing Stop и Stop Loss.
4. **Учет комиссий и проскальзывания:** моделируется комиссия тейкера (0.05%) и мейкера (0.02%).
5. **Финансовые метрики:** расчет коэффициента Шарпа, максимальной просадки (Drawdown), профит-фактора и кривой эквити.

---

## События RabbitMQ

**Публикуемые:**
- `signal.selected` — только при ручном override (`decision_source="manual_override"`).
- `signal.rejected` — отклонение сигнала.
- `trigger.scan` — принудительный запуск сканирования.
- `position.close_request` — запрос на закрытие позиции.
- `mode.changed` — смена торгового режима.

---

## Зависимости сервиса

- `fastapi`, `uvicorn`
- `sqlalchemy`, `alembic`
- `pandas`, `pandas-ta`, `numpy` (для бэктеста и расчетов)
- `trading-shared` (модели, события, шина RabbitMQ, метрики)
