# News-Filter Service

> **Режим по умолчанию — `collect` (с Фазы 2).** `NEWS_FILTER_MODE=collect`, `NIMBLE_ENABLED=false`: сервис собирает новости и Fear & Greed на момент `signal_ts`, сохраняет их в `TradeSignal.news_snapshot`, строит текстовую карточку `card_v1` единой функцией `shared.cards.card_v1.render_card` и сохраняет `card_text` / `card_schema_version`. **Nimble не вызывается**, `news_block` всегда `false`, на размер позиции `news_bypassed` не влияет (селектор в `collect` игнорирует оба флага). Если источники новостей недоступны, карточка всё равно строится (секции NEWS и MARKET SENTIMENT содержат `No news data available for this period.`), сигнал идёт дальше. Режим `decide` (решения по Nimble, описаны ниже) сохранён для Фазы 6.

В карточку попадают только новости с временем публикации в `(signal_ts − 24 ч, signal_ts]`; сырой снимок хранится целиком, карточка может быть пересобрана из `card_inputs` + `news_snapshot`.

Новостные признаки для торговых сигналов на decision-модели **Nimble** (Фаза 1 в `ROADMAP.md`). Сервис не генерирует
текст: на каждый сигнал он задаёт модели фиксированный набор типизированных вопросов и получает **вероятности по
вариантам**. Результат пишется в `TradeSignal.news_features` и уходит дальше в `signal.scored`.

```
signal.raw ─► news-filter ─► signal.scored ─► selector ─► signal.selected ─► order-executor
               │  источники → state (текст) → Nimble → вероятности
               └─ TradeSignal.news_features (JSONB)
```

---

## ⚠ Контракт Nimble: НЕ проверен вживую

API `POST {NIMBLE_URL}/v1/systemone` описан только в `ROADMAP.md` («state + questions типов choice / noul / score →
вероятности по вариантам»). На момент написания `llm-server` был недоступен из окружения разработки, поэтому
**реальный формат запроса/ответа не сверен**. Клиент реализован под предполагаемый формат ниже; весь формат-зависимый код
изолирован в двух функциях `nimble_client.build_request` и `nimble_client.parse_response` (+ фейк-сервер
`tests/fake_nimble.py`). Если реальный контракт отличается — правятся только они.

Предполагаемый запрос:
```json
{
  "model": "nimble-v3:9b-q4_K_M",
  "state": "Asset: ETH (ETHUSDT)...\nPlanned trade: LONG.\n...",
  "questions": [
    {"id": "adverse_event", "type": "noul", "question": "Is there a materially negative event ...?", "options": ["yes", "no"]},
    {"id": "event_type", "type": "choice", "question": "...", "options": ["hack", "delisting", "...", "none"]}
  ]
}
```
Предполагаемый ответ:
```json
{"answers": {"adverse_event": {"yes": 0.91, "no": 0.09}, "event_type": {"hack": 0.84, "none": 0.02}}}
```
Неизвестное (проверить при первом контакте с сервером, `scripts/validate_nimble.py --limit 3`):
имя/вложенность полей ответа; смысл типа `noul` (здесь трактуется как бинарный yes/no); нужен ли Ollama-путь
`/api/...` вместо `/v1/systemone`; формат `score` (здесь — распределение по «1»..«5»). **Заменить этот раздел реальным
примером после проверки.**

---

## Схема вопросов (`schema.py`, `SCHEMA_VERSION = 1`)

| id | тип | варианты (fallback выделен) | использование |
|----|-----|-----------------------------|---------------|
| `adverse_event` | noul | yes / **no** | hard-block при p(yes) ≥ `NEWS_ADVERSE_BLOCK_THRESHOLD` |
| `event_type` | choice | hack, delisting, regulatory, exploit, listing, partnership, upgrade, macro, noise, **none** | фича |
| `direction_bias` | choice | bullish / bearish / **neutral** | фича |
| `direction_conflict` | noul | yes / **no** | фича (в state передаётся направление сделки LONG/SHORT) |
| `market_regime` | choice | risk_on / risk_off / **neutral** | фича, **один запрос на `scan_id`** |
| `news_relevance` | score | 1…5 (**1**) | фича, математическое ожидание |

Правила: ответ — закрытое множество (неизвестные варианты отбрасываются, вероятности нормируются); нет пригодного ответа →
fallback-вариант и пометка в `fallbacks_used`; **без ответа на `adverse_event` весь результат считается недоступным**
(bypass). Согласованность между вопросами проверяется в коде (`warnings`), числа не меняются. Любое изменение вопросов,
вариантов или формулировок = новый `SCHEMA_VERSION` (входит в ключ кэша и пишется в `news_features`).

## `news_features`

```json
{
  "status": "ok",                    // ok | partial (нет market_regime) | unavailable
  "schema_version": 1, "model": "nimble-v3:9b-q4_K_M", "direction": "long",
  "adverse_event_p": 0.91,
  "event_type": {"top": "hack", "p": 0.84, "probs": {"...": 0.0}},
  "direction_bias": {"top": "bearish", "p": 0.8, "probs": {"...": 0.0}},
  "direction_conflict_p": 0.9,
  "news_relevance": {"expected": 4.6, "probs": {"1": 0.0, "...": 0.0}},
  "market_regime": {"top": "risk_off", "p": 0.7, "probs": {"...": 0.0}},
  "fallbacks_used": [], "warnings": [],
  "sources": {"window_hours": 24, "cryptopanic_symbol": 3, "binance_announcements": 1, "cryptopanic_general": 5, "fear_greed": true, "funding": true, "state_chars": 2210},
  "from_cache": false, "latency_ms": 420, "news_block": true, "block_threshold": 0.7
}
```
При недоступности Nimble: ровно `{"status": "unavailable"}`, `news_bypassed=true`.

## Источники и state (`enrichment.py`, `state.py`)

CryptoPanic (по символу и общие; нужен `CRYPTOPANIC_API_KEY`, формат API v1 `posts/` **не проверен**, ключа не было), анонсы Binance,
Fear & Greed, строка funding/OI из сигнала (классификация по `FUNDING_THRESHOLD` / `FUNDING_EXTREME_THRESHOLD`). Только новости
с временем публикации за последние 24 ч (без времени — отбрасываются), новые сверху, до 8 на источник, заголовок ≤ 200
символов, общий бюджет state 24 000 символов (≈ 6K токенов при контексте 32K; сначала отбрасываются самые низкоприоритетные).
Источник, который не ответил, пропускается; сервис не падает.

## Клиент (`nimble_client.py`)

httpx async, таймаут `NIMBLE_TIMEOUT_SECONDS` (3 с), **1 ретрай** (таймаут / соединение / 5xx; 4xx — без ретрая), кэш ответов в Redis
по `(scope=symbol или regime:scan_id, sha1(model + state), SCHEMA_VERSION)` на `NIMBLE_CACHE_TTL_SECONDS` (15 мин).
**Circuit breaker:** после неудачи 30 с запросы к Nimble не отправляются (сразу bypass), чтобы лежащий сервер не добавлял
6 с задержки к каждому сигналу.

## Решения downstream

- `news_block = adverse_event_p ≥ NEWS_ADVERSE_BLOCK_THRESHOLD` (по умолчанию **0.70**, не подбирался; калибровка — Фаза 2/6).
  `selector` → сигнал `REJECTED` (`reject_reason="news_block: p(adverse_event)=0.93"`), `signal.rejected(rejected_by="news_block")`.
- `news_bypassed=true` → `selector` публикует `size_factor = NEWS_BYPASS_SIZE_FACTOR` (0.5); `order-executor` умножает размер
  позиции **после** риск-менеджера на `min(size_factor, 1)`.

## Метрики (порт 8015)

`nimble_request_duration_seconds`, `nimble_unavailable_total{reason}`, `trading_news_adverse_event_probability`,
`trading_news_block_total`, `trading_news_processed_total{status}`, `trading_news_bypassed_total{reason}`,
`trading_news_filter_duration_seconds`. Дашборд Grafana **News Filter**.

## Валидация

`tests/data/news_validation.jsonl` — 100 размеченных ситуаций (хак 14, делистинг 10, иск/регулятор 10, листинг 12,
партнёрство 10, апгрейд 10, шум 20, макро 14). `scripts/validate_nimble.py --url http://llm-server:11434 --bench 60`
печатает точность по полям, распределение p(adverse_event), recall/ложные блокировки при 0.5/0.7/0.9 и латентность
(цель p95 < 1 с). Запускать при любой смене модели/кванта. `tests/fake_nimble.py` — keyword-фейк для тестов и e2e
(проверяет проводку, **не качество модели**).

## Запуск

```bash
cd services/news-filter && pip install -e . && python -m news_filter.main
docker build -t trading/news-filter:latest -f services/news-filter/Dockerfile .
```

## События RabbitMQ

Потребляет `signal.raw`; публикует `signal.scored` (`news_features`, `news_bypassed`, `news_block`, `scan_id`).
