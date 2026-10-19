# card_v1 — как строится карточка и чем она отличается от примера в контракте

Контракт: `docs/training/dataset-contract.md`, раздел 3. Эти заметки описывают реализацию (Фаза 2); сам контракт не менялся.

## Один рендер, один анализ

* `shared/cards/card_v1.py::render_card(inputs, news, regime)` — единственная функция, которая пишет текст карточки. Её вызывают: `news-filter` (боевые сигналы), replay и экспорт (экспорт карточку **не рендерит**, а отдаёт сохранённый `card_text`). Тест `tests/test_replay.py::test_live_card_equals_replay_card_byte_for_byte` проверяет, что одинаковые свечи через боевой и replay-путь дают побайтно одинаковую карточку и одинаковые `CardInputs`.
* `signal_generator/analysis.py::analyze_frame(df_15m, df_1h, df_4h, ctx)` — единственная логика анализа (без I/O и без часов). Боевой сканер собирает контекст из биржи, replay — из архива.
* Карточка строится только из `CardInputs` (сериализуемый снимок, `TradeSignal.card_inputs` / `replay_candidates.card_inputs`) + `NewsSnapshot` + `SentimentSnapshot`. Пересборка из БД не требует повторного анализа.
* В карточку не попадают решение системы, `confidence`-порог, вероятности, `selector_score`, `reject_reason`, любые метки (тест на запрещённые слова).

## Когда «сейчас»

`signal_ts` = граница последней **закрытой** 15m-свечи (например, 07:15:00Z — свеча 07:00–07:15 закрыта). В анализ идут только свечи с `open_time + интервал ≤ signal_ts` (15m, 1h, 4h, BTC). Окна фиксированы внутри `analyze_frame`: 15m и BTC 15m — последние 2880 свечей (30 дней), 1h — 60, 4h — 50, BTC 1h — 100; индикаторы считаются по последним 200 барам 15m. Боевой сканер запускается в `:00/:15/:30/:45` + 10 с и анализирует свечу, которая только что закрылась.

## Откуда значения

| Секция | Источник |
|---|---|
| SETUP | `entry` = close закрытой свечи; SL/TP — ATR-уровни и order block (`calculate_adaptive_risk_levels`); цены форматируются по `tickSize` символа (боевой — `exchangeInfo`, replay — закэшированный `exchangeInfo` **на сегодня**, исторические tickSize в архиве не хранятся); сессия и день недели — по расписанию (`TRADING_SESSION_*`, `TRADING_TIMEZONE`) на `signal_ts`. |
| TREND | EMA 20/50/200 на 15m (`aligned`, только если 20>50>200 или наоборот); тренд 1h/4h: EMA20 vs EMA50, `neutral` при разнице < 0.1 % цены; ADX и режим из `VolatilityAnalyzer`. |
| MOMENTUM | RSI(14), RSI 6 баров назад (`rising/falling` при Δ>2), MACD-гистограмма и её динамика, Stochastic RSI (%K). |
| VOLATILITY | ATR(14) в % цены; перцентиль ATR% среди последних ≤ 30 дней 15m-баров (окно в днях пишется честно, `atr_percentile_days`); Bollinger: squeeze/wide/normal по перцентилю ширины. |
| VOLUME | объём / SMA(20); OBV (знак изменения за 20 баров); 24h quote volume = сумма `quote_volume` последних 96 баров (одинаково в бою и replay). |
| MARKET STRUCTURE | `MarketStructureAnalyzer`: структура считается на **1h** (если ≥ 30 свечей, иначе на 15m) — в тексте стоит реальный таймфрейм. Последние swing high/low. |
| DERIVATIVES | funding — последняя выплаченная ставка на `signal_ts`; OI — снимок за 5 минут; изменение за 4 ч; ликвидации за 1 ч. |
| BTC CONTEXT | тренд BTC 15m/1h (close vs EMA20/EMA50); корреляция 15m-логдоходностей с BTC за ≤ 30 дней по общим `open_time`, **со знаком**; согласованность с учётом знака (отрицательная корреляция инвертирует ожидание). Для BTCUSDT корреляция `1.00 (self)`. |
| SCORE | `WeightedScoringEngine`: technical score и конфлюенции (идентификаторы: `ema_alignment, rsi_momentum, macd_aligned, volume_expansion, htf_aligned, market_structure, funding_favorable`; всего 7). |
| NEWS / SENTIMENT | боевой путь: CryptoPanic (по символу и общие), анонсы Binance, Fear & Greed — только с временем ≤ `signal_ts` и не старше 24 ч; `TradeSignal.news_snapshot` хранит сырой снимок, в карточку идёт ограниченная выборка (до 6 + 3 + 3 строк). |

## Что недоступно в replay (поле → текст в карточке)

* NEWS и MARKET SENTIMENT — `No news data available for this period.` (новости и Fear & Greed не архивируются; `news_present=false` для всего replay).
* Ликвидации — `Liquidations last 1h: not available.` (архива нет). То же в боевом `DRY_RUN`: источник не опрашивается.
* OI-изменение за 4 ч — `Open interest change over 4h not available.`, если для дня нет архива метрик Binance (`data.binance.vision/.../metrics`). В бою источник — `openInterestHist` (≈ 30 дней).
* Оценка ликвидаций по теням свечей (`dry_run`) включена в replay, как и в боевом `DRY_RUN`.

## Отклонения от контракта (решения принимает владелец)

1. **`decision` у replay** — `{"source": "none", "confidence": <x>, "approved": null, "reason": "no_rule_yet"}`: правила решения появятся в Фазе 3.
2. **День недели.** В примере контракта «2026-10-16 … (Thursday)», но 16.10.2026 — пятница; карточка печатает реальный день недели.
3. **Идентификаторы конфлюенций** — реальные 7 факторов движка, а не пример из контракта (`bos_confirmed`, `btc_aligned` в движке нет).
4. **Структура рынка** измеряется на 1h, поэтому в тексте «on 1h», а не «on 15m».
5. **«No negative events found.»** — детерминированное правило по ключевым словам заголовков (`hack, exploit, delist, lawsuit, …` в `NEGATIVE_KEYWORDS`), а не оценка модели. Если слова найдены — строка `Possible negative events in headlines: …`.
6. **Подпись `Correlation(30d)`** фиксирована, даже если истории меньше 30 дней (в `REVIEW_BACKLOG` для card_v2).
7. **Funding-метки:** `neutral` при |ставка| < 0.03 %, `elevated` до 0.1 %, выше — `extreme` (в примере контракта 0.012 % = neutral).
8. **Блок `Session`** — по расписанию, а не по ручному override (в бою ручной режим не отражается в карточке).
9. **Replay и сессионный фильтр.** По умолчанию replay пропускает шаги, на которых по расписанию бой был бы в QUIET (как бой); поэтому `Session: ACTIVE` у всех replay-карточек. `--no-session-gate` снимает фильтр.
10. **Разметка.** `tp_hit` — «полный TP раньше любого стопа»; прибыльный выход по трейлингу/безубытку после TP1/TP2 помечается `sl_hit` с `r_multiple > 0` (в `REVIEW_BACKLOG`). `mfe_r`/`mae_r` считаются, пока позиция открыта (не за всё окно). `r_multiple` без комиссий, `fees_r` отдельно (в JSONL контракта поля `fees_r` нет — хранится в БД).
11. **Вселенная replay** включает не только криптовалюты: на Binance USD-M торгуются «TradFi»-перпетуалы (золото, серебро, нефть, акции), они попадают в топ по обороту так же, как попали бы в боевой скан.
