# Binance Trading Platform

Высоконадежная микросервисная платформа для алгоритмической торговли на Binance Futures (USDT-M) с интеграцией локальной LLM (Ollama), адаптивным машинным обучением, умным управлением позициями и полным стеком мониторинга Prometheus + Grafana.

---

## Архитектура системы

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

## Микросервисы платформы

| Сервис | Описание | Порт сервиса | Порт Prometheus |
|--------|----------|--------------|-----------------|
| `api-gateway` | REST API, управление сессиями, запуск бэктестов (`/stats/backtest`), прокси сигналов | `8000` | `8000` (`/metrics`) |
| `signal-generator` | Сканер рынка (Top-30 USDT), мульти-факторный scoring, свечные паттерны, модель предпочтений LightGBM, автокалибровка весов | — | `8011` |
| `llm-filter` | Обогащение сигналов через локальную модель `qwen3.5:9b`, проверка новостей CryptoPanic и индекса Fear & Greed, A/B/C грейдирование, fallback bypass | — | `8015` |
| `order-executor` | Умное исполнение ордеров (Partial TP 1:1/1:2, Breakeven SL, Trailing Stop ATR, Time-based exit), портфельный риск-менеджер (лимиты, корреляция, DD) | — | `8012` |
| `signal-tracker` | Трекинг сигналов (TP/SL/Neutral), матрица исходов (True Positive, False Positive, Missed, Correct Rejection) | — | `8013` |
| `telegram-bot` | Интерактивный Telegram Dashboard v2: нативное меню, карточки сигналов с A/B/C бейджами, сбор причин отклонения/закрытия, графики matplotlib | — | `8014` |
| `websocket-service` | Real-time цены котировок Binance Futures через WebSocket в Redis (TTL 60s) | `8001` | — |
| `prometheus` | Сбор и хранение метрик со всех микросервисов платформы | `9090` | — |
| `grafana` | Дашборды мониторинга платформы (anonymous admin) | `3000` | — |

---

## Торговые режимы (Trading Session Modes)

1. **ACTIVE (09:00–18:00 UTC+5, Алматы):**
   - Сканер запускается каждые 15 минут.
   - Сигналы обогащаются через `llm-filter` и отправляются в Telegram с кнопками подтверждения.
   - Срок жизни сигналов (`expires_at`) ограничен концом сессии (18:00).
2. **QUIET (18:00–09:00 + автоматический / ручной):**
   - Сканер не генерирует алерты, но собирает ночные снимки рынка для утреннего брифинга.
3. **Автоматический переход в QUIET:**
   - При достижении дневной просадки `-3%` бот автоматически переходит в режим `QUIET` (только наблюдение).
4. **Emergency Kill Switch:**
   - При дневной просадке `-5%` полностью блокируется открытие новых позиций до ручного сброса.
5. **Ручное управление режимом:**
   - В Telegram: `/mode quiet [hours]` или `/mode active`.
   - Через REST API: `POST /api/v1/mode {"mode": "quiet", "until": "..."}`.

---

## Ключевой функционал

### 1. Умное управление позициями (Smart Position Management)
- **Partial Take Profit:**
  - **TP1 (50% объема):** закрывается при достижении 1:1 Risk/Reward.
  - **Breakeven:** Stop Loss мгновенно переносится в безубыток (на цену входа) после взятия TP1.
  - **TP2 (30% объема):** закрывается при достижении 1:2 Risk/Reward.
  - **Runner (20% объема):** удерживается с динамическим Trailing Stop.
- **Trailing Stop:** дистанция трейлинга составляет $1.0 \times \text{ATR}(14)$ от пика цены.
- **Time-Based Exit:** автоматическое закрытие позиции, если за 2 часа движение цены составило менее 0.3%.

### 2. Портфельный риск-менеджмент (Portfolio Risk Manager)
- Не более 5 одновременно открытых позиций.
- Экспозиция на один инструмент: не более 20% от депозита.
- Защита от корреляции: не более 2 однонаправленных позиций по активам с высокой корреляцией.
- Защита от серий убытков: при 3 убыточных сделках подряд рабочий размер ордера временно снижается на 50%.
- Динамический риск: размер риска (1%, 2%, 3%) переключается в реальном времени через Telegram `/settings`.

### 3. LLM-Фильтрация и анализ (Ollama + Qwen 3.5)
- Локальный инференс на выделенном сервере (AMD Ryzen 5 5600 / 12GB VRAM).
- Строгая JSON-схема: скор качества (1-10), вердикт (`APPROVE`/`REJECT`/`ADJUST`), риски, теги, корректировка SL/TP.
- Грейдирование сигналов:
  - 🟢 **Grade A (8–10):** мощный сетап с высокой вероятностью успеха.
  - 🟡 **Grade B (5–7):** рабочий сетап для ручного подтверждения.
  - 🔴 **Grade C (1–4):** слабый сетап (фильтруется согласно настройкам).
- **Fallback Passthrough:** при отключении или недоступности LLM-сервера пайплайн не останавливается — сигналы маркируются флагом `⚠️ LLM offline — raw signal`.

### 4. Встроенный движок бэктестинга (Backtest Engine)
- Эндпоинт `POST /api/v1/stats/backtest` и Telegram-команда `/backtest [SYMBOL] [days]`.
- Загрузка реальных 15m/1h исторических свечей Binance Futures.
- Побарная симуляция без заглядывания в будущее (no lookahead bias).
- Моделирование комиссий Binance (0.02% maker / 0.05% taker) и проскальзывания.
- Расчет метрик: Win Rate, Profit Factor, Max Drawdown, Sharpe Ratio, кривая эквити (Equity Curve).

### 5. Утренний брифинг (Morning Briefing v2)
- Автоматическая рассылка в **08:30 Almaty** или по команде `/briefing`.
- **Market Heatmap:** генерация изображения тепловой карты топ-30 монет (сетка 5×6) через headless Matplotlib.
- Статистика ночной сессии, данные ликвидаций, спайки фандинга, CryptoPanic новости и индекс Fear & Greed.
- Макро-план от LLM с рекомендацией чувствительности фильтров.

### 6. Мониторинг и Observability (Prometheus + Grafana)
- Сквозные метрики во всех микросервисах через `shared.metrics`.
- 4 преднастроенных дашборда в Grafana:
  1. **Trading Performance** — PnL, Winrate, Volume, Max Drawdown, Equity.
  2. **Signal Quality** — распределение скоринга, сходимость алго и LLM, грейды A/B/C.
  3. **System Health** — задержка сканирования, очереди RabbitMQ, пулы соединений БД, Redis.
  4. **LLM Filter Stats** — время инференса, Bypass rate, нагрузка на модель.

---

## Быстрый старт

### 1. Подготовка конфигурации

Скопируйте пример окружения и заполните ключи:
```bash
cp .env.example .env
# Заполните Binance API ключи, Telegram токен и доступ к сервисам
```

Пример основных переменных `.env`:
```ini
DATABASE_URL=postgresql+psycopg2://trading:trading@localhost:5432/trading
RABBITMQ_URL=amqp://trading:trading@localhost:5672/
REDIS_URL=redis://localhost:6379/0

BINANCE_API_KEY=your_key
BINANCE_API_SECRET=your_secret
BINANCE_TESTNET=false

TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id

DRY_RUN=true
RISK_PER_TRADE=0.02
LEVERAGE=3

OLLAMA_URL=http://192.168.1.20:11434
LLM_MODEL=qwen3.5:9b
LLM_ENABLED=true
```

### 2. Запуск через Docker Compose (локально)

```bash
# Сборка и запуск всех сервисов
docker compose up -d --build

# Проверка статуса контейнеров
docker compose ps

# Просмотр логов
docker compose logs -f telegram-bot
```

### 3. Деплой в K3s-кластер

```bash
# Применение манифестов платформы
kubectl apply -f infra/k8s/namespace.yaml
kubectl apply -f infra/k8s/configmap.yaml
kubectl apply -f infra/k8s/secrets.yaml
kubectl apply -f infra/k8s/

# Развертывание мониторинга (Prometheus + Grafana)
kubectl apply -f infra/monitoring/services.yaml
kubectl apply -f infra/monitoring/prometheus.yaml
kubectl apply -f infra/monitoring/dashboards-cm.yaml
kubectl apply -f infra/monitoring/grafana.yaml

# Проверка статуса подов
kubectl get pods -n trading
```

---

## Telegram Команды (Dashboard v2)

| Команда | Описание |
|---------|----------|
| `/start` | Приветствие и справка по доступным функциям |
| `/status` | Баланс аккаунта, текущий режим (ACTIVE/QUIET), риск |
| `/mode [active\|quiet] [hours]` | Переключение режима работы платформы |
| `/scan` | Принудительный запуск сканирования рынка |
| `/signals` | Список ожидающих сигналов |
| `/pending` | Карточки сигналов с кнопками Approve / Reject |
| `/positions` | Открытые позиции с PnL и кнопками частичного/полного закрытия |
| `/close <id>` | Закрытие позиции по идентификатору |
| `/report` | Сводка по завершенным сделкам и статистике |
| `/approved` | История одобренных и исполненных сделок |
| `/rejected` | Список отклонённых сигналов с зафиксированными причинами |
| `/missed` | Анализ упущенной прибыли по отклоненным сетапам |
| `/analytics` | 3-панельный график: кривая капитала (30d), PnL по инструментам, донат винрейта |
| `/journal` | Таймлайн торговых действий трейдера и закрытых позиций за текущую сессию |
| `/watchlist` | Просмотр приоритетного списка монет (`/watchlist add SYMBOL`, `/watchlist remove SYMBOL`) |
| `/alert <SYM> <PRICE>` | Установка ценового уведомления с мониторингом каждые 25 сек |
| `/settings` | Интерактивное инлайн-меню: Риск (1/2/3%), LLM On/Off, Мин. грейд (A / A+B), Мин. скор |
| `/explain <id>` | Детальный разбор сетапа, индикаторов и заключения LLM по ID сигнала |
| `/briefing` | Внеочередной запуск утреннего брифинга с отправкой тепловой карты рынка |
| `/backtest [SYM] [days]` | Симуляция торговой стратегии с генерацией отчета и графика эквити |

---

## Основные REST API Эндпоинты

### Health & Observability
- `GET /health` — проверка работоспособности сервиса
- `GET /ready` — K8s readiness probe
- `GET /metrics` — Prometheus метрики (порты 8000, 8011–8015)

### Signals & Scanning
- `GET /api/v1/signals?status=pending` — получение списка сигналов
- `GET /api/v1/signals/{id}` — детальная информация по сигналу
- `POST /api/v1/signals/scan` — запуск немедленного сканирования
- `POST /api/v1/signals/{id}/approve` — ручное подтверждение сигнала
- `POST /api/v1/signals/{id}/reject` — отклонение сигнала с фиксацией причины

### Positions & Risk
- `GET /api/v1/positions/open` — открытые позиции (с рассчитанной маржой и notional)
- `GET /api/v1/positions/history` — история закрытых сделок
- `POST /api/v1/positions/{id}/close` — асинхронный запрос закрытия позиции

### Backtesting & Analytics
- `POST /api/v1/stats/backtest` — запуск бэктеста по историческим данным:
  ```json
  {
    "symbol": "BTCUSDT",
    "timeframe": "15m",
    "days": 14,
    "initial_balance": 1000.0
  }
  ```
- `GET /api/v1/stats/summary` — финансовая сводка
- `GET /api/v1/stats/accuracy` — точность сигналов и исходы

---

## Структура репозитория

```
trading-bot/
├── shared/                       # Общая библиотека (models, events, mq, metrics)
│   ├── src/shared/
│   │   ├── models/              # SQLAlchemy: TradeSignal, ExecutedTrade, TraderAction, SystemState
│   │   ├── events/              # Pydantic-события RabbitMQ (SignalRaw, SignalCreated, TradeExecuted, etc.)
│   │   ├── mq/                  # Асинхронный aio-pika клиент
│   │   ├── metrics.py           # Единый экспортер метрик Prometheus
│   │   ├── binance_client.py    # Асинхронный клиент Binance Futures
│   │   └── database.py          # Сессии и подключение к PostgreSQL
│   └── alembic/                 # Миграции структуры базы данных
├── services/
│   ├── api-gateway/             # FastAPI REST шлюз + движок бэктестинга
│   │   └── src/api_gateway/backtest/  # Engine бэктестера
│   ├── signal-generator/        # Сканер рынка, скоринг, свечные паттерны, ML Preference & Auto-Calibration
│   ├── llm-filter/              # Сервис LLM-фильтрации (Ollama, CryptoPanic, Fear&Greed, Fallback)
│   ├── order-executor/          # Исполнение ордеров, Smart Position Manager (TP1/TP2/Trailing/Time-exit), Risk Manager
│   ├── signal-tracker/          # Резолюция сигналов, Outcome Decision Matrix (TP/FP/Missed)
│   ├── telegram-bot/            # Telegram-бот (Dashboard v2, графики matplotlib, инлайн-настройки)
│   └── websocket-service/       # WebSocket-клиент котировок Binance в Redis
├── infra/
│   ├── k8s/                     # Kubernetes манифесты (Deployments, Services, ConfigMaps, Secrets)
│   └── monitoring/              # Мониторинг (Prometheus, Grafana, 4 дашборда)
├── docs/                        # Подробная техническая документация по компонентам
└── docker-compose.yml           # Локальное окружение для разработки
```

---

## Лицензия

MIT
