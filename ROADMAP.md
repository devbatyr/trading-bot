# ROADMAP — Автономный выбор сигналов

> **Статус:** план утверждён к реализации
> **Дата:** 2026-10-14
> **Решение:** человек выходит из петли принятия решений. Свободный LLM-анализ (Qwen через Ollama) удаляется.
> Выбор сделки делает ранкер на числовых признаках, обученный на исходах. Новости и рыночный фон
> оценивает decision-модель **Bespoke-Nimble-9B-v3** через типизированные вопросы.
> Исторические данные (trader_actions, старые сигналы, preference model) **не используются** — стартуем с нуля.

---

## 0. Принципы

1. **Человек не принимает решений по сделкам.** Telegram остаётся каналом уведомлений и аварийного стопа (`/pause`, `/resume`, `/close`), но не каналом подтверждения.
2. **Ничего не генерирует текст в критическом пути.** Любая модель в пайплайне возвращает числа (вероятности, скор), которые можно логировать, сравнивать и прогонять через бэктест.
3. **Учимся на исходах, а не на мнениях.** Целевая переменная ранкера — реализованный результат сигнала (R-multiple / TP-SL), а не «одобрил бы трейдер».
4. **Данные берём из истории рынка, а не ждём месяцами.** Сканер прогоняется по историческим свечам (replay), это даёт тысячи размеченных кандидатов до первой живой сделки.
5. **Автономия включается поэтапно.** Shadow → Paper → Live с минимальным риском → Live. Каждый переход по измеримым критериям.
6. **Риск-менеджер — последний фильтр и единственный источник правды по лимитам.** Ни одна модель не может его обойти.

---

## 1. Целевая архитектура

```
signal-generator                news-filter (Nimble)              selector                 order-executor
┌────────────────┐   signal.raw  ┌──────────────────┐ signal.scored ┌────────────────┐ signal.selected ┌────────────────┐
│ scanner        │──────────────▶│ CryptoPanic      │──────────────▶│ собирает всех  │────────────────▶│ risk_manager   │
│ scoring        │               │ Binance announce │               │ кандидатов     │                 │ (последний     │
│ direction      │               │ Fear & Greed     │               │ одного скана   │                 │  фильтр)       │
│ indicators     │               │ ──▶ Nimble       │               │ ранжирует      │                 │ executor       │
│ risk levels    │               │ /v1/systemone    │               │ берёт top-k    │                 │ position_mgr   │
└────────────────┘               │ ──▶ вероятности  │               │ режет по риску │                 └───────┬────────┘
                                 └──────────────────┘               └───────┬────────┘                         │
                                                                            │ signal.rejected (auto)           │ trade.executed
                                                                            ▼                                  ▼
                                                                    signal-tracker ◀──────────────────── telegram-bot
                                                                    (разметка исходов,                   (только уведомления,
                                                                     R-multiple, датасет)                 /pause /resume /close)
```

Изменения относительно текущей схемы:

| Было | Станет |
|---|---|
| `llm-filter`: Qwen пишет JSON-анализ, грейд A/B/C, таймаут 15 с | `news-filter`: Nimble отвечает на типизированные вопросы по новостям, ~0.2–0.5 с, детерминированно |
| `signal.created` → Telegram → кнопки Approve/Reject → `signal.approved` | `signal.scored` → `selector` → `signal.selected` → executor. `approved_by="auto"` |
| `PreferenceModel` предсказывает одобрение трейдера | `SelectorModel` (LightGBM ranker) предсказывает исход сигнала |
| Калибровка весов по действиям трейдера | Калибровка только по исходам (TP/SL/R) |
| Telegram — центр управления | Telegram — лента событий + аварийные команды |

---

## 2. Фазы

### Фаза 0 — Чистка и подготовка (фундамент)

Цель: убрать всё, что завязано на человека и на генеративную LLM, не ломая исполнение.

- [ ] **Удалить генеративный LLM-анализ.** Из `services/llm-filter`: `ollama_client.py`, `prompt_builder.py`, `models.py` (LLMAnalysisResponse), грейды A/B/C, `calculate_grade`. Переименовать сервис в `news-filter`.
- [ ] **Удалить модель предпочтений трейдера.** `services/signal-generator/src/signal_generator/ml/preference_model.py`, поле `trader_approval_prob` из событий и сканера, панели в Telegram, использование в `calibration.py`.
- [ ] **Калибровка (`calibration.py`)**: оставить только контур по исходам. Убрать любые чтения `TraderAction` как сигнала качества.
- [ ] **Telegram-бот**: убрать кнопки Approve/Reject и команды `/pending`, `/approved`, `/rejected`, `/missed` в их нынешнем смысле. Оставить: `/status`, `/positions`, `/close`, `/report`, `/analytics`, `/journal`, `/backtest`, `/briefing`, `/settings` (риск), добавить `/pause`, `/resume`, `/selector` (статус модели).
- [ ] **API Gateway**: эндпоинты `approve`/`reject` оставить только как аварийный ручной путь с явным флагом `manual_override=true`, по умолчанию выключены через конфиг `MANUAL_OVERRIDE_ENABLED=false`.
- [ ] **События** (`shared/src/shared/events/signal.py`): добавить `SignalScoredEvent` (`signal.scored`) и `SignalSelectedEvent` (`signal.selected`). Удалить поля `llm_grade`, `llm_analysis`, `llm_bypassed` из `SignalCreatedEvent` (либо упразднить `signal.created`).
- [ ] **Модель `TradeSignal`**: колонки `llm_grade`, `llm_analysis` → заменить на `news_features JSONB`, `selector_score FLOAT`, `selector_rank INT`, `selector_model_version TEXT`, `decision_source TEXT` (`auto` / `manual_override`). Alembic-миграция `004_selector_and_news_features`.
- [ ] **Чистый старт данных**: новая БД или truncate `trade_signals`, `signal_outcomes`, `trader_actions`, `executed_trades`, `calibration_logs`. Старые данные не мигрируем.
- [ ] **Prometheus/Grafana**: дашборд «LLM Filter Stats» → «News Filter (Nimble)», добавить дашборд «Selector».
- [ ] **Пройти аудит из `evolution-plan.md` часть I**: без человека некому заметить кривой сигнал. Проверить и закрыть пункты 2, 3, 4, 5, 6, 10, 11 (таймзоны, `signal_id=0`, невалидные outcome, направление корреляции, дубликаты при открытой позиции, блокирующие HTTP).

**Готово, когда:** пайплайн `scanner → news-filter → selector(заглушка: пропускает всех) → executor` работает в `DRY_RUN=true`, Telegram только уведомляет.

---

### Фаза 1 — News-filter на Nimble

Цель: заменить свободный анализ Qwen на детерминированные вероятности по новостному фону.

**Модель и запуск**
- Ollama на существующем LLM-сервере: `ollama pull nimble-v3:9b-q4_K_M` (5.6 GB) как стартовый вариант под 12 GB VRAM; `nimble-v3:9b-q8_0` (9.5 GB) — проверить, влезает ли вместе с KV-кэшем. Удалить `qwen3.5:9b`, чтобы не делить память.
- Эндпоинт: `POST http://llm-server:11434/v1/systemone` (не chat). Вход: `state` (текст) + `questions` (типы `choice` / `noul` / `score`). Выход: вероятности по вариантам.
- Контекст 32K токенов, запрос должен влезать целиком — обрезаем новости до N последних за 24 ч.
- **Лицензия:** v3 — CC BY-NC 4.0 (некоммерческая). Для личной торговли принимаем. Если понадобится чистота — `nimble` (v2) под Apache 2.0, API тот же.

**Источники текста** (уже есть в `enrichment.py`): CryptoPanic по символу и общие, Binance announcements, Fear & Greed. Добавить: funding/OI спайки как текстовую строку контекста (Nimble читает только текст).

**Схема вопросов (первая версия)** — файл `services/news-filter/src/news_filter/schema.py`:

| Поле | Тип | Вопрос | Использование |
|---|---|---|---|
| `adverse_event` | noul | Есть ли за последние 24 ч материально негативное событие для данного актива (взлом, делистинг, иск, остановка вывода, деанонс команды)? | hard-block при p ≥ порог |
| `event_type` | choice | hack / delisting / regulatory / exploit / listing / partnership / upgrade / macro / noise / none | категориальная фича |
| `direction_bias` | choice | bullish / bearish / neutral — куда новостной фон толкает актив на горизонте 4 ч | фича + конфликт с направлением сигнала |
| `direction_conflict` | noul | Противоречит ли новостной фон направлению сделки (LONG/SHORT из сигнала)? | фича, мягкий штраф |
| `market_regime` | choice | risk_on / risk_off / neutral — общий фон по BTC/макро + Fear&Greed | фича, общая для всего скана |
| `news_relevance` | score | 1–5 насколько новости вообще относятся к этому активу | вес остальных ответов |

Правила: всегда есть вариант-fallback (`none` / `noise`), каждое поле оценивается независимо, проверка согласованности в коде. Пороги для hard-block **не берём из головы** — калибруем на replay-данных в Фазе 2 и фиксируем в конфиге.

**Реализация**
- [ ] `services/news-filter/src/news_filter/nimble_client.py`: httpx-клиент к `/v1/systemone`, таймаут 3 с, ретрай 1, кэш ответов в Redis по `(symbol, hash(news))` на 15 мин. Общий `market_regime` — один запрос на скан, не на символ.
- [ ] `consumer.py`: `signal.raw` → обогащение → Nimble → запись `news_features` в `TradeSignal` → публикация `signal.scored`.
- [ ] **Fallback**: Nimble недоступен → `news_features = {"status": "unavailable"}`, все вероятности `null`, флаг `news_bypassed=true`. Selector при этом работает только на технических фичах и **снижает размер позиции на 50 %** (конфиг `NEWS_BYPASS_SIZE_FACTOR`).
- [ ] Метрики: `nimble_request_duration_seconds`, `nimble_unavailable_total`, распределение `adverse_event` p, доля hard-block.
- [ ] Валидационный набор: 100 ручных примеров новостей (хак/делистинг/листинг/шум) для проверки, что квант Q4 отвечает разумно. Пороги перепроверять при смене кванта.

**Готово, когда:** на каждом сигнале в БД лежит `news_features` с вероятностями, p95 латентности < 1 с, hard-block срабатывает на синтетических «хак»-новостях.

---

### Фаза 2 — Данные с нуля: replay и разметка

Цель: получить обучающий датасет без ожидания месяцев живой торговли.

**2.1 Replay-движок (главный источник данных)**
- [ ] Вынести из `scanner.analyze_symbol` чистую функцию `analyze_frame(df_15m, df_1h, df_4h, context) -> AnalysisResult | None` без I/O.
- [ ] `services/signal-generator/src/signal_generator/replay/`: прогон этой функции по историческим свечам Binance Futures (топ-50 по объёму, 15m, глубина 12–18 месяцев) с шагом 15 минут, без заглядывания вперёд. Переиспользовать загрузчик свечей и логику исполнения из `api-gateway/backtest/engine.py`.
- [ ] Для каждого кандидата сохранять: все фичи сканера (`technical_score`, категории `CategoryScores`, `confluence_count`, RR, ATR-перцентиль, funding, OI change, BTC-корреляция и направление BTC, час/день), состояние «портфеля» на тот момент (сколько кандидатов в этом же скане, режим рынка).
- [ ] **Разметка исхода** по будущим свечам в окне `signal_tracking_window_hours` (4 ч, проверить также 8 и 12): `r_multiple` (реализованный R с учётом частичного TP1/TP2/трейлинга из `position_manager.py`), `tp_hit` / `sl_hit` / `neutral`, `mae`/`mfe` (макс. неблагоприятное/благоприятное движение), `bars_to_outcome`.
- [ ] Исторические новости для Nimble-фич в replay недоступны в полном объёме → в первой версии ранкера news-фичи обучаются **только на живых данных** (Фаза 6), а replay даёт технический ранкер. Это осознанное ограничение.
- [ ] Хранение: таблица `replay_candidates` (отдельно от боевых `trade_signals`), экспорт в parquet для обучения.

**2.2 Живая разметка (shadow mode)**
- [ ] `signal-tracker/resolver.py`: заменить TP/SL на тройку `outcome`, `r_multiple`, `mfe/mae`. Убрать `"positive"/"negative"` строки.
- [ ] Все сигналы, прошедшие сканер (включая отклонённые selector-ом), размечаются по исходу — это даёт честные данные о том, что мы **не** взяли (`correct_rejection` / `missed_opportunity`).
- [ ] Датасет-экспорт: `GET /api/v1/dataset/export?from=&to=` → parquet с фичами и лейблами.

**Готово, когда:** есть ≥ 20 000 размеченных кандидатов из replay и работает ежедневный экспорт живых данных.

---

### Фаза 3 — Selector (ранкер)

Цель: из N кандидатов одного скана выбрать top-k с максимальным ожидаемым R при ограничениях риск-менеджера.

**Интерфейс** — `services/selector/src/selector/`:
```
select(candidates: list[ScoredSignal], portfolio: PortfolioState) -> SelectionResult
    .selected: list[(signal_id, score, rank, size_factor)]
    .rejected: list[(signal_id, reason)]
    .model_version, .baseline_scores
```
`PortfolioState` берётся из `risk_manager.py`: открытые позиции, экспозиция по символам, корреляционные кластеры, дневной PnL, loss streak, режим (ACTIVE/QUIET/KILLED).

**3.1 Бейзлайны (обязательны, иначе нечего сравнивать)**
- `B0 take_all`: всё, что прошло `min_confidence` и риск-менеджер.
- `B1 top_confidence`: сортировка по `confidence`, top-k.
- `B2 top_confidence + news_block`: B1 + hard-block по `adverse_event`.
- `B3 random`: случайные k из прошедших порог.

**3.2 Модель**
- [ ] LightGBM, цель — регрессия на `r_multiple` (клип в [-1.5, +4]) **или** бинарная `r_multiple > 0` с калибровкой; выбрать по бэктесту. Ранжирование внутри скана: `lambdarank` с группой = скан, если регрессия проигрывает.
- [ ] Фичи: все числовые из Фазы 2 + `news_features` (где есть) + контекст портфеля. Категориальные (`event_type`, `market_regime`, `higher_tf_trend`) как native categorical.
- [ ] Валидация **только walk-forward по времени** (обучение на [t0, t1), тест на [t1, t2)), никакого случайного split. Метрики: средний R на сделку, PF, Sharpe, max DD, hit-rate, и обязательно сравнение с B0–B3 на тех же окнах.
- [ ] Выбор k: не константа, а «брать пока `expected_r ≥ r_threshold` и риск-менеджер пускает». Порог подбирается на валидации.
- [ ] Размер позиции: `size_factor = clip(expected_r / r_ref, 0.5, 1.5)` × штраф за `news_bypassed`. Итоговый риск на сделку всё равно ограничен `risk_per_trade`.
- [ ] Артефакт модели: версионируется (`selector_v{date}_{hash}.pkl` + json с метриками и фичами), хранится в PVC/S3, версия пишется в каждый `TradeSignal`.
- [ ] `GET /api/v1/selector/status`, `/selector/metrics`, `/selector/compare` (модель vs бейзлайны на последнем окне).

**3.3 Поток**
- [ ] `selector` слушает `signal.scored`, буферизует кандидатов одного скана (ключ `scan_id`, окно ожидания 20 с после последнего события), принимает решение пачкой, публикует `signal.selected` и `signal.rejected(rejected_by="selector", reason=...)`.
- [ ] Отклонённые тоже размечаются трекером (для `missed_opportunity`).

**Готово, когда:** на walk-forward бэктесте модель стабильно (≥ 3 из 4 окон) обходит B1 и B2 по среднему R и PF, не проигрывая по max DD более чем на 20 %.

---

### Фаза 4 — Автономное исполнение

Цель: `signal.selected` → сделка без участия человека, с жёсткими стоп-кранами.

- [ ] `order-executor/consumer.py`: подписка на `signal.selected` вместо `signal.approved`. `approved_by="auto"`, `decision_source="auto"`.
- [ ] Исправить `signal_id=0` в `TradeClosedEvent` (аудит п.4).
- [ ] Риск-менеджер остаётся последним фильтром. Лимиты на старте автономии жёстче текущих: `max_positions=3`, `risk_per_trade=0.5 %`, экспозиция на символ ≤ 10 %, не более 1 позиции в корреляционном кластере.
- [ ] Стоп-краны (все уже частично есть, довести): дневная DD −2 % → QUIET, −4 % → KILL до ручного `/resume`; 3 убытка подряд → размер ×0.5; 5 подряд → QUIET до конца дня; аномальная частота сигналов (> 2× медианы за скан) → скан пропускается и алерт.
- [ ] **Watchdog**: если `news-filter` или `selector` не отвечают > 2 сканов подряд — новые позиции не открываются, открытые ведёт `position_manager`. Алерт в Telegram.
- [ ] Idempotency: `signal.selected` обрабатывается ровно один раз (ключ в Redis `exec:{signal_id}`), повторная доставка из RabbitMQ не открывает вторую позицию.
- [ ] Telegram: карточка «Открыта сделка» с причинами выбора (score, rank, top-3 фичи по SHAP, news-флаги); карточка «Отклонено selector-ом» в дайджесте раз в час, не по одному.
- [ ] Команды: `/pause [hours]` (= QUIET), `/resume`, `/close <id>`, `/kill` (закрыть всё и KILL), `/selector` (версия модели, метрики последнего окна).

**Готово, когда:** в `DRY_RUN=true` сутки работы без ручного вмешательства, все сделки трассируются `signal → selected → executed → closed → outcome`.

---

### Фаза 5 — Валидация и переход в live

| Этап | Режим | Длительность | Критерий перехода дальше |
|---|---|---|---|
| Shadow | selector решает, executor **не** исполняет, трекер размечает | 2 недели | selector ≥ B1/B2 по среднему R на живых данных, нет падений пайплайна |
| Paper | `DRY_RUN=true`, полная симуляция с комиссиями и проскальзыванием | 4 недели | PF ≥ 1.3, max DD ≤ 6 %, ≥ 60 закрытых сделок, модель ≥ бейзлайнов |
| Live-min | реальные ордера, `risk_per_trade=0.25 %`, `max_positions=2`, `LEVERAGE=2` | 4 недели | расхождение paper vs live по среднему R ≤ 30 % (проскальзывание, исполнение) |
| Live | целевые параметры риска из `/settings` | — | еженедельный отчёт, champion/challenger (Фаза 6) |

Каждый переход — ручное решение по отчёту `/selector compare`, а не автоматический. Это единственное место, где человек остаётся.

---

### Фаза 6 — Непрерывное обучение

- [ ] Еженедельный retrain selector-а на replay + живых данных (живые с весом ×3), walk-forward проверка, деплой только если challenger ≥ champion на последних 4 окнах. Иначе champion остаётся.
- [ ] С накоплением ≥ 500 живых сигналов с `news_features` — включить news-фичи в модель и измерить их вклад (SHAP). Если вклад нулевой — Nimble остаётся только как hard-block по `adverse_event`.
- [ ] Калибровка порогов Nimble (`adverse_event`, `direction_conflict`) по живым исходам раз в месяц.
- [ ] Drift-мониторинг: распределение `selector_score`, доля hard-block, средний R по неделям; алерт при выходе за 2σ.
- [ ] Дообучение самого Nimble (LoRA по контрастным парам) — **не раньше**, чем будет ≥ 2 000 размеченных новостных событий. До этого только пороги.

---

## 3. Что удаляем, что оставляем

**Удаляем:** `ollama_client.py`, `prompt_builder.py`, LLM-грейды, `preference_model.py`, `trader_approval_prob`, кнопки Approve/Reject, обучение на `trader_actions`, панели «LLM Filter Stats», `qwen3.5:9b` с сервера.

**Оставляем и используем:** `scanner`/`scoring`/`direction`/`indicators`, `enrichment.py` (источники новостей), `risk_manager.py`, `position_manager.py`, `executor.py`, `resolver.py` (переработать лейблы), `backtest/engine.py` (основа replay), сессии ACTIVE/QUIET, Prometheus/Grafana, Helm/k8s.

**Новое:** сервис `news-filter` (Nimble), сервис `selector`, replay-движок, события `signal.scored` / `signal.selected`, таблица `replay_candidates`, миграция 004.

---

## 4. Конфигурация (новые переменные)

```ini
# News filter
NIMBLE_URL=http://llm-server:11434
NIMBLE_MODEL=nimble-v3:9b-q4_K_M
NIMBLE_TIMEOUT_SECONDS=3
NIMBLE_CACHE_TTL_SECONDS=900
NEWS_ADVERSE_BLOCK_THRESHOLD=0.70      # калибруется в Фазе 2/6
NEWS_BYPASS_SIZE_FACTOR=0.5

# Selector
SELECTOR_MODEL_PATH=/models/selector/current.pkl
SELECTOR_R_THRESHOLD=0.3               # подбирается на валидации
SELECTOR_BATCH_WAIT_SECONDS=20
SELECTOR_MODE=shadow                   # shadow | paper | live

# Автономия и стоп-краны
MANUAL_OVERRIDE_ENABLED=false
AUTO_MAX_POSITIONS=3
AUTO_DD_QUIET_PCT=2.0
AUTO_DD_KILL_PCT=4.0
AUTO_LOSS_STREAK_HALVE=3
AUTO_LOSS_STREAK_QUIET=5
```

Удаляются: `LLM_ENABLED`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, `LLM_CACHE_TTL_SECONDS`, `LLM_MIN_GRADE_FOR_TELEGRAM`, `PREFERENCE_MODEL_PATH`.

---

## 5. Риски и как их закрываем

| Риск | Мера |
|---|---|
| Ранкер переобучится на replay (режим рынка 2025–2026 ≠ будущий) | walk-forward, сравнение с бейзлайнами, champion/challenger, жёсткие лимиты риска на старте |
| Nimble не знает финансов, кванты Q4 искажают вероятности | используем только для текстовых событий (хак/делистинг/направление новостей), пороги калибруем на своих данных, валидационный набор из 100 примеров |
| News-фичи недоступны в replay → модель v1 их не видит | Nimble в v1 работает как hard-block и как логируемая фича; в модель входит с Фазы 6 |
| Без человека кривой сигнал уходит в рынок | аудит из evolution-plan до автономии, watchdog, idempotency, стоп-краны по DD и серии убытков |
| Лицензия Nimble v3 некоммерческая | личное использование; при необходимости переход на v2 (Apache 2.0) без изменения кода |
| Один GPU на 12 GB: Nimble + что-то ещё не влезет | Qwen удаляем; стартуем с Q4_K_M (5.6 GB), Q8_0 только после проверки памяти |
| Проскальзывание в live не совпадает с paper | этап Live-min с риском 0.25 % и сравнением paper vs live |

---

## 6. Метрики успеха проекта

- Средний R на сделку selector-а > B1 (`top_confidence`) и > B2 (`+news_block`) на 3 из 4 walk-forward окон.
- Profit Factor ≥ 1.3, max DD ≤ 6 % на этапе Paper (≥ 60 сделок).
- p95 латентности `signal.raw → signal.selected` < 5 с.
- 0 ручных подтверждений в боевом контуре; все вмешательства человека — только `/pause`, `/resume`, `/close`, `/kill`.
- Каждая сделка объяснима: версия модели, score, rank, top-3 фичи, news-флаги хранятся в `TradeSignal`.

---

## 7. Порядок работ (сводно)

1. Фаза 0 — чистка, события, миграция, аудит багов.
2. Фаза 1 — news-filter на Nimble, fallback, метрики.
3. Фаза 2 — replay-движок, разметка R-multiple, экспорт датасета.
4. Фаза 3 — бейзлайны, LightGBM selector, walk-forward.
5. Фаза 4 — автономный executor, стоп-краны, watchdog, Telegram-уведомления.
6. Фаза 5 — Shadow → Paper → Live-min → Live.
7. Фаза 6 — retrain, drift, подключение news-фич в модель.
