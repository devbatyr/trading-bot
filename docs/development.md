# Локальная разработка

Запуск всей платформы на ноутбуке через Docker Compose.

## Быстрый старт

```bash
# 1. Скопировать настройки (опционально - работает и без ключей в DRY_RUN)
cp .env.example .env
# Отредактировать .env: вставить Binance/Telegram ключи

# 2. Поднять всё
docker compose up -d

# 3. Проверить статус
docker compose ps
```

Все контейнеры должны быть `healthy`/`running` через ~30-60 секунд (первая сборка образов дольше).

## Что поднимается

| Сервис | Адрес | Назначение |
|--------|-------|------------|
| API Gateway | http://localhost:8000 | REST API |
| RabbitMQ UI | http://localhost:15672 | Очереди (login: trading / trading) |
| PostgreSQL | localhost:5432 | База (trading / trading / trading) |
| Redis | localhost:6379 | Кэш цен |
| WebSocket Service | http://localhost:8001 | Real-time цены |

## Проверка работы

```bash
# Health check
curl http://localhost:8000/health

# Список сигналов
curl http://localhost:8000/api/v1/signals

# Статистика
curl http://localhost:8000/api/v1/stats/summary

# Текущая цена (websocket-service)
curl http://localhost:8001/price/BTCUSDT

# Режим работы
curl http://localhost:8000/api/v1/mode

# Переключить в quiet
curl -X POST http://localhost:8000/api/v1/mode \
  -H "Content-Type: application/json" \
  -d '{"mode":"quiet"}'
```

## Логи

```bash
# Все сервисы
docker compose logs -f

# Конкретный сервис
docker compose logs -f api-gateway
docker compose logs -f signal-generator
docker compose logs -f order-executor
```

## Полезные команды

```bash
# Перезапустить сервис
docker compose restart api-gateway

# Пересобрать после изменения кода
docker compose up -d --build

# Полная очистка (включая данные БД)
docker compose down -v

# Остановить без удаления данных
docker compose down
```

## Отладка сервиса без Docker

Если нужно быстро отлаживать один сервис локально (python), а инфраструктуру держать в Docker:

```bash
# 1. Поднять только инфраструктуру
docker compose up -d postgres redis rabbitmq

# 2. Запустить сервис локально
export DATABASE_URL=postgresql://trading:trading@localhost:5432/trading
export RABBITMQ_URL=amqp://trading:trading@localhost:5672/
export REDIS_URL=redis://localhost:6379/0

cd shared && pip install -e . && cd ..

cd services/api-gateway
pip install -e .
alembic upgrade head
uvicorn api_gateway.main:app --reload
```

## Применение миграций вручную

```bash
docker compose run --rm migrate
```

## RabbitMQ UI

1. Открыть http://localhost:15672
2. Логин/пароль: trading / trading
3. Вкладка **Queues** - смотреть очереди и сообщения
4. Вкладка **Exchanges** - exchange `trading` (topic)

Очереди:
- `signal.created` - новые сигналы → telegram-bot
- `signal.approved` - аппрув → order-executor
- `trigger.scan` - ручной скан → signal-generator
- `trigger.resolve` - триггер резолюции → signal-tracker
- `signals.resolved` - результаты → telegram-bot
- `trade.executed` - исполнение → telegram-bot
- `trade.closed` - закрытие позиции → telegram-bot
- `position.close_request` - запрос закрытия → order-executor
- `mode.changed` - смена режима → signal-generator
- `morning.briefing` - утренний отчёт → telegram-bot

## Тестирование через Telegram

Бот регистрирует нативное меню команд (кнопка `Menu` у поля ввода).
Полный цикл проверки:

1. `/scan` — запустить сканирование рынка
2. На карточке сигнала нажать `✅ Approve` → откроется позиция
3. `/positions` — увидеть позиции (Entry, Order, PnL) + кнопка `🔒 Close`
4. Нажать `🔒 Close` → позиция закрылась
5. `/report` — сводка по сделкам

## Ограничения локальной версии

- `DRY_RUN=true` по умолчанию — реальные ордера не исполняются
- В dry-run баланс берётся с Binance (сейчас `$0`), поэтому поле `Order`
  (margin/size) в позициях будет нулевым — это нормально до пополнения
- Без Binance ключей сигналы не генерируются
- Telegram отключен без токена
