# Руководство по локальной разработке

Инструкции по развертыванию, отладке и локальному тестированию всех микросервисов платформы с использованием Docker Compose и виртуальных окружений Python.

---

## Быстрый старт (Docker Compose)

### 1. Подготовка конфигурации
```bash
# Скопировать пример переменных окружения
cp .env.example .env
```
В файле `.env` можно указать ключи Binance Futures (или оставить пустыми для работы в режиме `DRY_RUN=true`), токен Telegram-бота (аварийное ручное approve/reject включается `MANUAL_OVERRIDE_ENABLED=true`, по умолчанию выключено).

### 2. Запуск контейнеров
```bash
# Сборка и фоновый запуск всех микросервисов
docker compose up -d --build

# Проверка статуса сервисов
docker compose ps
```

Контейнеры перейдут в статус `running`/`healthy` в течение 30–60 секунд.

---

## Таблица локальных сервисов и портов

| Сервис | Локальный адрес | Назначение |
|--------|-----------------|------------|
| **API Gateway** | `http://localhost:8000` | REST API, OpenAPI docs (`/docs`), метрики (`/metrics`) |
| **RabbitMQ Management** | `http://localhost:15672` | Очереди сообщений (логин: `trading` / пароль: `trading`) |
| **PostgreSQL** | `localhost:5432` | База данных (база: `trading`, пользователь: `trading`) |
| **Redis** | `localhost:6379` | Кэш цен, настройки сессий |
| **WebSocket Service** | `http://localhost:8001` | Трансляция live-тикера Binance Futures |
| **News Filter** | Внутренний контейнер | `signal.raw` → `signal.scored` (новостные признаки; пока сквозной) |
| **Selector** | Внутренний контейнер | `signal.scored` → `signal.selected` (пока заглушка: выбирает всех) |
| **Signal Generator** | Внутренний контейнер | Сканер Top-30 пар, технический скоринг, свечные паттерны |
| **Order Executor** | Внутренний контейнер | Исполнение ордеров, частичный TP/SL, риск-менеджмент |
| **Signal Tracker** | Внутренний контейнер | Определение исходов сделок и матрица обратной связи |
| **Telegram Bot** | Внутренний контейнер | Dashboard v2, нативное меню, сбор причин решений |

---

## Проверка работоспособности через API

```bash
# 1. Проверка доступности API Gateway
curl http://localhost:8000/health

# 2. Получение текущего торгового режима
curl http://localhost:8000/api/v1/mode

# 3. Список ожидающих подтверждения сигналов
curl http://localhost:8000/api/v1/signals?status=pending

# 4. Проверка котировки из WebSocket сервиса
curl http://localhost:8001/price/BTCUSDT

# 5. Запуск бэктеста по историческим данным
curl -X POST http://localhost:8000/api/v1/stats/backtest \
  -H "Content-Type: application/json" \
  -d '{"symbol": "BTCUSDT", "timeframe": "15m", "days": 7, "initial_balance": 1000.0}'
```

---

## Логирование и отладка

```bash
# Просмотр логов всех сервисов в реальном времени
docker compose logs -f

# Логи конкретного сервиса
docker compose logs -f telegram-bot
docker compose logs -f news-filter selector
docker compose logs -f order-executor
docker compose logs -f signal-generator
```

---

## Отладка отдельного сервиса без Docker

Если нужно быстро вносить правки в код одного микросервиса с перезагрузкой:

1. Запустите в Docker только инфраструктуру:
   ```bash
   docker compose up -d postgres redis rabbitmq
   ```

2. Экспортируйте переменные окружения:
   ```bash
   export DATABASE_URL=postgresql+psycopg2://trading:trading@localhost:5432/trading
   export RABBITMQ_URL=amqp://trading:trading@localhost:5672/
   export REDIS_URL=redis://localhost:6379/0
   export DRY_RUN=true
   ```

3. Установите библиотеку `shared` в режиме разработки:
   ```bash
   cd shared
   pip install -e .
   cd ..
   ```

4. Запустите нужный сервис локально:
   ```bash
   # Например, API Gateway с автоматическим reload:
   cd services/api-gateway
   pip install -e .
   alembic upgrade head
   uvicorn api_gateway.main:app --reload --port 8000
   ```

---

## Применение миграций базы данных вручную

```bash
# Через Docker Compose:
docker compose run --rm migrate

# Либо локально:
cd shared
alembic upgrade head
```

---

## Проверка торгового цикла в Telegram

1. Запустите сканирование рынка: `/scan`.
2. Сигнал сам пройдёт `news-filter → selector → order-executor`: откроется позиция (в режиме `DRY_RUN` виртуально, с записью в `executed_trades`), в Telegram придёт информационная карточка «Открыта сделка». Ничего подтверждать не нужно.
4. Нажмите `/positions` — бот отобразит активные позиции с динамическим PnL и кнопками частичного/полного закрытия.
5. Нажмите `🔒 Close` — появится клавиатура выбора причины закрытия (`Фиксация прибыли`, `Сокращение риска` и др.), после чего действие запишется в таблицу аудита `trader_actions`.
6. Проверьте графики аналитики: `/analytics` (3-панельный темный график).
7. Настройте параметры бота: `/settings` (инлайн-кнопки риска 1/2/3%).
8. Остановить открытие новых сделок: `/pause`, вернуть: `/resume`.

## Схема БД

Таблицы создаёт только alembic (сервис `migrate` в compose, init-контейнер api-gateway в k8s). Сервисы при старте лишь проверяют, что `alembic_version` равен `shared.database.EXPECTED_SCHEMA_REVISION` (ждут до 60 с, иначе выходят с понятной ошибкой). При добавлении миграции обновите эту константу — `tests/test_schema_version.py` это проверяет.

## Конвенция времени

В Python — naive UTC (`datetime.utcnow()`), в БД — `timestamptz`, сессия БД принудительно в UTC (`shared.database`); значения из БД перед арифметикой пропускать через `shared.timeutil.to_naive_utc`.

## News-filter и Nimble

Настройки: `NIMBLE_URL`, `NIMBLE_MODEL`, `NIMBLE_TIMEOUT_SECONDS`, `NIMBLE_CACHE_TTL_SECONDS`, `NEWS_ADVERSE_BLOCK_THRESHOLD`, `NEWS_BYPASS_SIZE_FACTOR`, `CRYPTOPANIC_API_KEY`. Подробности и статус контракта — `docs/news-filter.md`.

Без настоящего Nimble: `python tests/fake_nimble.py --port 11434` (keyword-фейк) или e2e-оверлей `docker compose -f docker-compose.yml -f tests/e2e/docker-compose.fake-nimble.yml up -d` (`FAKE_HACK_ASSETS=ETH,SOL` — «хак» в новостях этих активов). Проверка модели: `python scripts/validate_nimble.py --url http://llm-server:11434 --bench 60`.

## Replay и датасет (Фаза 2)

Replay прогоняет ту же `analyze_frame`, что и боевой сканер, по историческим свечам Binance USD-M (данные — публичные архивы `data.binance.vision`, ключи не нужны), строит карточки `card_v1`, размечает исходы и пишет всё в `replay_candidates` (боевые таблицы не затрагиваются).

```bash
export DATABASE_URL=postgresql+psycopg2://trading:trading@localhost:5432/trading   # после alembic upgrade head
python -m signal_generator.replay run --from 2026-01-01 --to 2026-10-18 --workers 4   # кэш: REPLAY_DATA_DIR (~/trading-bot-data/replay)
python -m signal_generator.replay run --from 2026-03-01 --to 2026-03-31 --symbols BTCUSDT --workers 1   # быстрая проверка (~30 с)
```
Прогон возобновляем: повторный запуск с тем же `--run-id` пропускает готовые шарды `<REPLAY_DATA_DIR>/runs/<run_id>/shards/<symbol>/<YYYY-MM>.jsonl` и даёт идентичный результат. Вселенная — топ-50 USDT-перпетуалов по обороту за 30 дней до начала каждого месяца (включая позже делистингованные), список по месяцам лежит в `replay_runs.universe`. Дедупликация: пока по символу есть «активный» сигнал (до исхода по метке или конца горизонта), новый не создаётся. По умолчанию действует тот же сессионный фильтр, что и в бою (расписание по `as_of`); `--no-session-gate` отключает его.

Нагрузка: полный прогон с `--workers 4` занимает все 4 ядра OptiPlex (~1 ч 15 мин на 2026-01..10) и конкурирует с боевым стеком на том же сервере. На боевом сервере запускать с `--workers 2` или через `nice -n 10`, повторные прогоны (расширение периода) — вне торговой сессии.

Экспорт датасета (контракт `docs/training/dataset-contract.md`):
```bash
curl 'localhost:8000/api/v1/dataset/export?source=all&from=2026-01-01&to=2026-10-18' > dataset.jsonl
python -m api_gateway.dataset_export --out dataset.jsonl --from 2026-01-01 --to 2026-10-18 --source all   # без HTTP
```

## Эксперименты Фазы 3

Любой параметр сканера/разметки/управления позицией задаётся файлом `experiments/<id>.json` (`ScannerConfig`, `shared/src/shared/scanner_config.py`; образец — `experiments/E00.json`, поведение по умолчанию). Без `--config` replay, боевой сканер, разметка и `position_manager` работают как раньше.

```bash
# 1. гипотеза записывается в docs/research/experiments.md ДО прогона; конфиг — копия E00.json с изменёнными полями
# 2. прогон (на этом сервере только --workers 2; отложенные 2026-09/10 в экспериментах не прогоняем)
python -m signal_generator.replay run --from 2026-01-01 --to 2026-08-31 --config experiments/E01.json --workers 2 --run-id E01-v1
# 3. оценка: помесячная таблица, экономика, критерий готовности, строка журнала, <REPLAY_DATA_DIR>/runs/E01-v1/readiness.json
python -I scripts/analysis/readiness.py --run-id E01-v1 --hypothesis "..." [--changes "..."]
python -I scripts/analysis/readiness.py --jsonl dataset.jsonl      # только таблица и экономика (в экспорте нет признаков)
```

- Параметры: геометрия стопа (`sl_atr_mult`, `sl_atr_timeframe`, `min_sl_pct`, `use_order_block_sl`, `min_risk_reward`), таймфреймы (`base_timeframe` 15m/1h, `higher_timeframes`, `horizon_hours`, `label_timeframe`), фильтры режима (`skip_weekends`, `min_atr_pct`, `one_signal_per_symbol_per_day`), политика позиции (`position_policy`: частичные выходы, безубыток, трейлинг, лимитный вход, комиссии/проскальзывание, выход по стагнации). Неизвестное поле в файле — ошибка; `id`/`description`/`hypothesis` — только пометки.
- Для базового таймфрейма 1h скачиваются 1h/4h/1d (15m не нужен, пока `label_timeframe` не задан отдельно). Свеча считается закрытой, если `open_time + интервал ≤ as_of`; дневные свечи — только закрытые.
- `run_id` по умолчанию содержит id эксперимента (`E01-replay-...`); полный конфиг лежит в `replay_runs.params` и в `<run_dir>/meta.json`.
- `readiness.py` скрывает отложенные месяцы 2026-09 и 2026-10: без `--include-holdout` ни одной цифры по ним нет. Флаг печатает предупреждение; для настройки его использовать нельзя.
- Живой стек на конфиг по умолчанию; чтобы сканер и трекер читали эксперимент, нужна переменная `SCANNER_CONFIG_PATH` (в compose/helm не прописана).

## Сборка образов

Зависимости закреплены в `shared/requirements.txt` и `services/*/requirements.txt` (`uv pip compile --python-version 3.12 --python-platform linux`). Слой с зависимостями кэшируется и меняется только вместе с requirements. На медленном канале собирайте образы по одному: `COMPOSE_PARALLEL_LIMIT=1 docker compose build`.

## Тесты

```bash
pip install -e shared pytest jsonschema pyarrow fastapi uvicorn httpx pandas numpy pandas-ta scipy apscheduler python-telegram-bot matplotlib
python -m pytest tests -q   # SQLite, без внешних сервисов
```

## Чистый старт данных

`scripts/reset_trading_data.sh` очищает `trade_signals`, `signal_outcomes`, `trader_actions`, `executed_trades`, `calibration_logs`. Требует `DATABASE_URL` и явного подтверждения (ввод имени БД или `--confirm <имя>`); `--print-only` только показывает SQL.
