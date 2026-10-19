# Контракт между trading-bot и проектом обучения Nimble

> Версия контракта: **1.2** (2026-10-19). Любое изменение формата — новая версия и запись в журнале изменений внизу файла.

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
  "group_id": "SOLUSDT:2026-10-16",
  "questions": {
    "reach_1r": {
      "type": "noul",
      "instructions": "Дойдёт ли цена до +1R (один размер стопа в сторону прибыли) раньше, чем до stop-loss, в течение горизонта сигнала?"
    }
  },
  "labels": {
    "reach_1r": false,
    "tp_hit": false,
    "outcome": "sl_hit",
    "r_multiple": -1.0,
    "fees_r": 0.13,
    "net_r": -1.13,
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
| `group_id` | да (с 1.2) | `{symbol}:{дата UTC}` — сигналы одного символа за одни сутки сильно коррелированы; разбиение train/valid/test не должно разрывать группу |
| `questions` | да | в формате Nimble (`noul` / `choice` / `score`). С 1.2 один вопрос `reach_1r` |
| `labels.reach_1r` | да (с 1.2) | `true` если цена дошла до +1R раньше, чем до стопа, в окне (`mfe_r ≥ 1` до выхода по стопу); `false` если стоп раньше; `null` если ни то ни другое за горизонт. Сбалансированная цель (~48 % в данных Фазы 2) — **основная цель обучения** |
| `labels.tp_hit` | да | `true` если полный TP взят раньше SL; `false` если SL раньше. Оставлен для совместимости, как цель обучения не используется: из-за частичных выходов положительных всего ~10 % |
| `labels.outcome` | да | `tp_hit` / `sl_hit` / `neutral`. Внимание: `sl_hit` включает стоп в безубыток после TP1 (R = +0.5) — смотреть `r_multiple`, а не название |
| `labels.r_multiple` | да | реализованный R с учётом частичного TP и трейлинга, **без комиссий**. Максимум при текущем управлении позицией — 1.5 |
| `labels.fees_r` | да (с 1.2) | комиссии всех исполнений в R (тейкер 0.05 % за исполнение); в данных Фазы 2 в среднем 0.23 R |
| `labels.net_r` | да (с 1.2) | `r_multiple − fees_r` — метрика, по которой оценивается экономика и сравниваются модели |
| `labels.mfe_r`, `labels.mae_r` | да | максимальное благоприятное / неблагоприятное движение в R |
| `decision` | да | что решила система в бою (для `replay` — что решило бы пороговое правило). **В контекст не входит** |
| `news_present` | да | были ли новости в карточке (`false` для всего replay) |

Правила:
- Строки с `outcome="neutral"` экспортируются; `reach_1r` у них может быть `true` (дошли до +1R, но не закрылись) или `null`. Обучающая сторона решает, как использовать `null`.
- Разбиение на train/valid/test делает обучающая сторона **строго по `signal_ts`** и **не разрывая `group_id`**. Экспорт не перемешивает и не разбивает.
- Один сигнал — одна строка. Повторные сигналы по тому же символу в соседних сканах не дедуплицируются, это задача обучающей стороны (поле `symbol` + `signal_ts`).

Эндпоинт экспорта: `GET /api/v1/dataset/export?from=2026-01-01&to=2026-10-01&source=replay|live|all` → JSONL stream.

---

## 2. Инференс (nimble-training → trading-bot)

HTTP-контракт повторяет форму запроса и ответа Ollama `systemone` (`docs.ollama.com/api/systemone`) для вопроса типа `noul`, плюс два наших поля версии.

Запрос:

```
POST {NIMBLE_URL}/v1/systemone
{
  "model": "trading-nimble:v1",
  "state": "<context из карточки>",
  "questions": { "reach_1r": { "type": "noul", "instructions": "..." } }
}
```

Ответ:

```
{
  "model": "trading-nimble:v1",
  "model_version": "v1-2026-11-03-a1b2c3",
  "answers": {
    "reach_1r": { "type": "noul", "noul": 0.71 }
  }
}
```

Правила разбора на стороне trading-bot:
- `answers.<name>.noul` — число от 0 до 1, вероятность ответа «да» (для `reach_1r` — что цена дойдёт до +1R раньше, чем до стопа). Вероятность «нет» = 1 − `noul`. Полей `answer` и `probabilities` в ответе нет. Решение `approve = noul ≥ DECISION_THRESHOLD` принимает бот.
- `model` — имя модели, как в запросе. `model_version` — строка, идентифицирующая адаптер и калибровку; бот пишет её в `TradeSignal.selector_model_version`. Штатный Ollama поле `model_version` не отдаёт: если его нет, бот подставляет значение `model`.
- Любые другие поля ответа (например, `usage`) бот игнорирует.
- Отсутствие `answers.<name>` или `noul` вне диапазона [0, 1] — ошибка контракта: сигнал помечается `news_bypassed`/`probability_unavailable`, решение остаётся за правилом по `confidence`.

Требования к серверу модели `nimble-training`:
- Отвечает за ≤ 1 с (p95) на карточку до 2 000 токенов.
- Детерминирован: одинаковый `state` → одинаковые вероятности. Это требование к серверу `nimble-training` (FastAPI-обёртка над скорером Nimble); штатный Ollama детерминизм не обещает.
- Отдаёт `calibration.json` по `GET /v1/models/{name}/calibration`: температура, таблица reliability (вероятность → фактическая частота) на тестовом окне, `trained_on_schema`. trading-bot использует её для отображения и проверки `schema_version`; порог решения задаётся конфигом.

Как именно сервер реализован (Ollama с кастомным адаптером или FastAPI-обёртка) — решает обучающая сторона. trading-bot видит только URL и имя модели. Благодаря форме ответа Ollama оба варианта работают без изменений в боте.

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

---

## 5. Журнал изменений

| Версия | Дата | Что изменилось | Почему |
|---|---|---|---|
| 1.0 | 2026-10-17 | Первая версия: JSONL-экспорт, инференс, карточка `card_v1` | — |
| 1.1 | 2026-10-19 | Раздел 2: ответ `systemone` приведён к реальной форме Ollama для `noul` — одно число `answers.<name>.noul` вместо `answer` + `probabilities`; добавлены `model`, `model_version` и правило подстановки; детерминизм стал требованием к серверу `nimble-training`, а не к любому `systemone`; описана обработка невалидного ответа. Разделы 1 и 3, `schema_version` и файл датасета не менялись | `nimble-training` проверил `docs.ollama.com/api/systemone`: штатный Ollama отвечает иначе, чем было записано, и вариант упаковать адаптер в Ollama был бы закрыт заранее |
| 1.2 | 2026-10-19 | Раздел 1: в `labels` добавлены `fees_r`, `net_r`, `reach_1r`; добавлен `group_id`; обучающий вопрос `reach_1r` вместо `tp_hit` (тот оставлен для совместимости); правило разбиения — по времени и не разрывая группу. Раздел 2: имя вопроса в примерах. Карточка `card_v1` и `schema_version` не менялись | Ревью Фазы 2 (`docs/reviews/phase-2-data-review.md`): `tp_hit` даёт 9.5 % положительных из-за частичных выходов, комиссии 0.23 R на сделку не были в экспорте, 55 % сигналов — повторы по символу в пределах 4 ч |
