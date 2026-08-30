# Binance Trading Platform

Микросервисная платформа для торговли на Binance Futures.

## Архитектура

```
┌─────────────────────────────────────────────────────────────────┐
│                        K3s Cluster                              │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────┐      │
│  │  api-gateway │  │   telegram   │  │ signal-generator │      │
│  │   (REST API) │  │     -bot     │  │   (scheduler)    │      │
│  └──────┬───────┘  └──────┬───────┘  └────────┬─────────┘      │
│         │                 │                   │                │
│         │                 └───────────────────┘                │
│         │                           │                          │
│         │                    ┌──────▼───────┐                   │
│         │                    │   RabbitMQ   │◀── host:5672      │
│         │                    │   (AMQP)     │                   │
│         │                    └──────┬───────┘                   │
│         │                           │                          │
│         │              ┌────────────┼────────────┐             │
│         │              ▼            ▼            ▼             │
│         │      ┌──────────┐ ┌──────────┐ ┌──────────┐        │
│         │      │ order-   │ │ signal-  │ │websocket │        │
│         │      │ executor │ │ tracker  │ │ -service │        │
│         │      └────┬─────┘ └──────────┘ └──────────┘        │
│         │           │                                        │
│         └───────────┼──────────────────────────────────────┘
│                     │                                        │
└─────────────────────┼────────────────────────────────────────┘
                      │
            ┌─────────▼──────────┐
            │    PostgreSQL      │◀── host:5432
            └────────────────────┘
```

## Сервисы

| Сервис | Описание | Порт |
|--------|----------|------|
| `api-gateway` | REST API для управления | 8000 |
| `signal-generator` | Сканирование рынка, генерация сигналов | - |
| `signal-tracker` | Резолюция истёкших сигналов | - |
| `order-executor` | Исполнение ордеров | - |
| `telegram-bot` | Telegram уведомления и управление | - |
| `websocket-service` | Real-time цены | 8001 |

## Быстрый старт

### 1. Клонирование и подготовка

```bash
git clone <repo>
cd binance-trading-platform
```

### 2. Настройка окружения

```bash
# Создайте .env файл в корне
cat > .env << EOF
# Database (PostgreSQL на хосте)
DATABASE_URL=postgresql://user:password@your-server:5432/binance_bot

# RabbitMQ (на хосте)
RABBITMQ_URL=amqp://user:password@your-server:5672/

# Redis (на хосте)
REDIS_URL=redis://your-server:6379/0

# Binance API
BINANCE_API_KEY=your_api_key
BINANCE_API_SECRET=your_api_secret
BINANCE_TESTNET=false

# Telegram
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id

# Trading
DRY_RUN=true
RISK_PER_TRADE=0.02
LEVERAGE=3
EOF
```

### 3. Сборка Docker образов

```bash
# Build all services
docker build -t trading/shared:latest -f shared/Dockerfile shared/
docker build -t trading/api-gateway:latest -f services/api-gateway/Dockerfile .
docker build -t trading/signal-generator:latest -f services/signal-generator/Dockerfile .
docker build -t trading/signal-tracker:latest -f services/signal-tracker/Dockerfile .
docker build -t trading/order-executor:latest -f services/order-executor/Dockerfile .
docker build -t trading/telegram-bot:latest -f services/telegram-bot/Dockerfile .
docker build -t trading/websocket-service:latest -f services/websocket-service/Dockerfile .
```

### 4. Деплой в k3s

```bash
# Применить манифесты
kubectl apply -f infra/k8s/namespace.yaml
kubectl apply -f infra/k8s/configmap.yaml
kubectl apply -f infra/k8s/secrets.yaml  # Обновите значения перед применением!
kubectl apply -f infra/k8s/
```

### 5. Проверка

```bash
# Проверить поды
kubectl get pods -n trading

# Логи сервиса
kubectl logs -n trading -l app=api-gateway

# Порт-форвардинг для тестирования
kubectl port-forward -n trading svc/api-gateway 8080:80
```

## API Endpoints

### Signals

```bash
# Получить список сигналов
curl http://localhost:8080/api/v1/signals?status=pending

# Апрув сигнала
curl -X POST http://localhost:8080/api/v1/signals/1/approve

# Реджект сигнала
curl -X POST http://localhost:8080/api/v1/signals/1/reject
```

### Positions

```bash
# Открытые позиции
curl http://localhost:8080/api/v1/positions/open

# Закрыть позицию
curl -X POST http://localhost:8080/api/v1/positions/1/close
```

### Stats

```bash
# Общая статистика
curl http://localhost:8080/api/v1/stats/summary

# Точность сигналов
curl http://localhost:8080/api/v1/stats/accuracy
```

## Разработка

### Локальный запуск

```bash
# Установить shared library
cd shared
pip install -e .

# Запуск API Gateway
cd services/api-gateway
pip install -e .
uvicorn api_gateway.main:app --reload

# Запуск Signal Generator
cd services/signal-generator
pip install -e .
python -m signal_generator.main
```

### Миграции базы данных

```bash
cd services/api-gateway
alembic revision --autogenerate -m "description"
alembic upgrade head
```

## Структура проекта

```
binance-trading-platform/
├── shared/                    # Общие библиотеки
│   ├── src/shared/
│   │   ├── models/           # SQLAlchemy модели
│   │   ├── events/           # Pydantic события
│   │   ├── mq/               # RabbitMQ клиент
│   │   ├── binance_client.py
│   │   ├── config.py
│   │   ├── database.py
│   │   └── logger.py
│   └── pyproject.toml
├── services/
│   ├── api-gateway/          # REST API
│   ├── signal-generator/     # Сканер рынка
│   ├── signal-tracker/       # Резолюция сигналов
│   ├── order-executor/       # Исполнение ордеров
│   ├── telegram-bot/         # Telegram бот
│   └── websocket-service/    # Real-time цены
├── infra/k8s/                # Kubernetes манифесты
└── docs/                     # Документация
```

## Переменные окружения

### Обязательные

| Переменная | Описание |
|------------|----------|
| `DATABASE_URL` | PostgreSQL connection string |
| `RABBITMQ_URL` | RabbitMQ connection string |
| `REDIS_URL` | Redis connection string |
| `BINANCE_API_KEY` | Binance API key |
| `BINANCE_API_SECRET` | Binance API secret |

### Опциональные

| Переменная | Описание | Default |
|------------|----------|---------|
| `DRY_RUN` | Режим симуляции | `true` |
| `RISK_PER_TRADE` | Риск на сделку | `0.02` |
| `LEVERAGE` | Плечо | `3` |
| `SCAN_INTERVAL_MINUTES` | Интервал сканирования | `15` |
| `TELEGRAM_ENABLED` | Telegram бот | `false` |

## Лицензия

MIT
