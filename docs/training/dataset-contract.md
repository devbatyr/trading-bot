# Контракт между trading-bot и проектом обучения Nimble

> Версия контракта: 1.0 (2026-10-17). Любое изменение формата — новая версия и запись здесь.

Два проекта, одна граница:

```
trading-bot ──(JSONL датасет, схема v1)──▶ nimble-training
trading-bot ◀──(HTTP /v1/systemone, модель trading-nimble:vN)── nimble-training
```

trading-bot ничего не знает про обучение. nimble-training ничего не знает про Binance, RabbitMQ и БД.

---

## 1. Экспорт датасета (trading-bot → nimble-training)

Файл: `dataset_{from}_{to}_v1.jsonl`, одна строка на сигнал. Кодировка UTF-8.

```json
{
  "id": "live:48213",
  "source": "live",
  "schema_version": "card_v1",
  "symbol": "SOLUSDT",
  "direction": "long",
  "signal_ts": "2026-10-16T07:15:00Z",
  "horizon_hours": 4,
  "context": "<полный текст карточки, см. раздел 3>",
  "questions": {
    "tp_hit": {
      "type": "noul",
      "instructions": "Дойдёт ли цена до take-profit раньше, чем до stop-loss, в течение горизонта сигнала?"
    }
  },
  "labels": {
    "tp_hit": false,
    "outcome": "sl_hit",
    "r_multiple": -1.0,
    "mfe_r": 0.42,
    "mae_r": -1.0,
    "bars_to_outcome": 7
  },
  "decision": {
    "source": "threshold_v1",
    "confidence": 83.4,
    "approved": false,
    "reason": "below_threshold"
  },
  "news_present": true
}
```

Поля:

| Поле | Обязательное | Описание |
|---|---|---|
| `id` | да | `live:{signal_id}` или `replay:{run_id}:{n}` |
| `source` | да | `live` или `replay` |
| `schema_version` | да | версия рендера карточки, сейчас `card_v1` |
| `signal_ts` | да | время сигнала, UTC, ISO-8601 |
| `horizon_hours` | да | окно разметки исхода |
| `context` | да | текст карточки. Только то, что было известно в момент `signal_ts`. Никаких данных из будущего |
| `questions` | да | в формате Nimble (`noul` / `choice` / `score`). В v1 один вопрос `tp_hit` |
| `labels.tp_hit` | да | `true` если TP раньше SL в окне; `false` если SL раньше TP; строка без касания обоих → `outcome="neutral"`, `tp_hit=null` |
| `labels.outcome` | да | `tp_hit` / `sl_hit` / `neutral` |
| `labels.r_multiple` | да | реализованный R с учётом частичного TP и трейлинга |
| `labels.mfe_r`, `labels.mae_r` | да | максимальное благоприятное / неблагоприятное движение в R |
| `decision` | да | что решила система в бою (для `replay` — что решило бы пороговое правило). **В контекст не входит** |
| `news_present` | да | были ли новости в карточке (`false` для всего replay) |

Правила:
- Строки с `outcome="neutral"` экспортируются, но помечены `tp_hit=null`. Обучающая сторона решает, использовать ли их (например, как `false` с меньшим весом).
- Разбиение на train/valid/test делает обучающая сторона **строго по `signal_ts`**. Экспорт не перемешивает и не разбивает.
- Один сигнал — одна строка. Повторные сигналы по тому же символу в соседних сканах не дедуплицируются, это задача обучающей стороны (поле `symbol` + `signal_ts`).

Эндпоинт экспорта: `GET /api/v1/dataset/export?from=2026-01-01&to=2026-10-01&source=replay|live|all` → JSONL stream.

---

## 2. Инференс (nimble-training → trading-bot)

HTTP-контракт идентичен Ollama `nimble-v3`:

```
POST {NIMBLE_URL}/v1/systemone
{
  "model": "trading-nimble:v1",
  "state": "<context из карточки>",
  "questions": { "tp_hit": { "type": "noul", "instructions": "..." } }
}
→ { "answers": { "tp_hit": { "answer": true, "probabilities": { "true": 0.71, "false": 0.29 } } } }
```

Требования к серверу модели:
- Отвечает за ≤ 1 с (p95) на карточку до 2 000 токенов.
- Детерминирован: одинаковый `state` → одинаковые вероятности.
- Возвращает `model` и `model_version` в ответе (или в заголовке), trading-bot пишет версию в `TradeSignal.selector_model_version`.
- Вместе с моделью поставляется `calibration.json`: температура и таблица reliability (вероятность → фактическая частота) на тестовом окне. trading-bot использует её только для отображения, порог решения задаётся конфигом.

Как именно сервер реализован (Ollama с кастомным адаптером, или тонкая FastAPI-обёртка над `nimble.scoring.CudaCandidateScorer`) — решает обучающая сторона. trading-bot видит только URL и имя модели.

---

## 3. Текстовая карточка `card_v1`

Карточка собирается **одной функцией** `render_card(signal, news, regime) -> str` и используется в трёх местах: replay, боевой пайплайн, экспорт. Запрещено иметь два рендера.

Структура (порядок секций фиксирован, пустые секции выводятся явно):

```
SETUP
Symbol: SOLUSDT (USDT-M perpetual). Direction: LONG. Timeframe: 15m.
Entry 142.30, stop-loss 139.80 (-1.76%), take-profit 147.30 (+3.51%), risk/reward 2.0.
Session: ACTIVE, 2026-10-16 12:15 Asia/Almaty (Thursday).

TREND
EMA 20/50/200 aligned bullish on 15m. 1h trend: bullish. 4h trend: neutral. ADX 27 (trending).

MOMENTUM
RSI(14) 58, rising from 44 over last 6 bars. MACD histogram positive and expanding. Stochastic RSI 71.

VOLATILITY
ATR(14) 1.9% of price, 62nd percentile over 30 days. Bollinger width normal, no squeeze.

VOLUME
Volume 1.6x SMA(20). OBV rising. 24h quote volume 412M USDT.

MARKET STRUCTURE
Break of structure confirmed on 15m (higher high above 141.90). Last swing low 139.95.

DERIVATIVES
Funding rate +0.012% (neutral). Open interest +3.1% over 4h. Liquidations last 1h: 2.4M USDT, 78% shorts.

BTC CONTEXT
BTC 15m trend bullish, 1h bullish. Correlation(30d) with BTC: 0.81 (high). BTC direction aligned with signal.

SCORE
Technical score 86.2 of 100. Confluence 6 of 7: ema_alignment, htf_1h_aligned, macd_bullish, volume_above_avg, bos_confirmed, btc_aligned.

NEWS (last 24h)
[2026-10-16 05:40 UTC] Solana Foundation announces Firedancer mainnet rollout schedule. (CryptoPanic, bullish votes 71%)
[2026-10-15 22:10 UTC] Binance adds SOL/USDT to margin cross 10x list. (Binance announcements)
No negative events found.

MARKET SENTIMENT
Fear & Greed index 61 (Greed), yesterday 55.
```

Правила рендера:
- Числа округляются до фиксированной точности (цена — как на бирже, проценты — 2 знака, индикаторы — целые или 1 знак).
- Никаких признаков, вычисленных по данным позже `signal_ts`.
- В replay секции `NEWS` и `MARKET SENTIMENT` выводятся как `No news data available for this period.` — модель должна видеть явное отсутствие, а не пустоту.
- Решение системы, вероятности Nimble, selector_score в карточку **не попадают**.
- Длина карточки ≤ 2 000 токенов; новости обрезаются по времени (самые свежие остаются), не по символам посреди строки.

---

## 4. Версионирование

- `schema_version` карточки меняется при любом изменении структуры или формулировок. Модель, обученная на `card_v1`, не должна получать `card_v2` без переобучения.
- Имя модели: `trading-nimble:v{N}` + в `calibration.json` поле `trained_on_schema: "card_v1"`. trading-bot при старте сверяет и отказывается работать при несовпадении.
