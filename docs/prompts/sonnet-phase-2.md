# Задание для Sonnet — Фаза 2: карточка, разметка, replay, экспорт

Автор: Opus (лид). Дата: 2026-10-19. Процесс — `docs/WORKFLOW.md`.

---

Ты исполнитель в проекте `trading-bot` (`/home/arendator/workspace/repos/trading-bot`). Реализуй **Фазу 2** из `ROADMAP.md`.

## Процесс
- Работаешь прямо в `main`. Один законченный шаг = один коммит `phase2: <что>` + `git push origin main`. `main` не должен оставаться сломанным: каждый коммит проходит `python -m pytest tests -q`.
- Перед стартом прочитай: `docs/WORKFLOW.md`, `ROADMAP.md` (Фаза 2, принципы), **`docs/training/dataset-contract.md` целиком**, `docs/REVIEW_BACKLOG.md`, `docs/architecture.md`, `docs/news-filter.md`, `docs/selector.md`, `docs/signal-tracker.md`.
- В конце пришли отчёт (формат внизу) и остановись.

## Цель
Проект становится генератором датасета по контракту `card_v1`: у каждого сигнала (живого и replay) есть текстовая карточка и метка исхода, и всё это отдаётся JSONL-экспортом.

## Главные инварианты (нарушение = фаза не принята)
1. **Один рендер.** `render_card` существует в одном месте (`shared/src/shared/cards/card_v1.py`) и вызывается в бою, в replay и при экспорте. Второго рендера, копии или «упрощённой версии» быть не должно.
2. **Одна логика анализа.** Replay и бой вызывают одну и ту же чистую функцию анализа. Разница только в том, откуда пришли свечи и какое «сейчас».
3. **Нет данных из будущего.** В момент `signal_ts` используются только закрытые свечи (15m/1h/4h) с `close_time ≤ signal_ts`, funding/OI/новости с меткой времени ≤ `signal_ts`. Никаких `datetime.now()` внутри анализа и рендера: время передаётся параметром.
4. **Контракт не меняем.** Структура карточки, поля JSONL и вопрос `tp_hit` — ровно как в контракте. Если что-то в контракте нельзя выполнить честно, не обходи это молча: сделай ближайший честный вариант и запиши его в отчёт в «Отклонения от контракта». Решение примет владелец.

## Шаги

### Шаг 0. Мелочь в доках
`docs/development.md`, раздел «Тесты»: в команду установки добавь `matplotlib`. Без него 3 теста telegram-bot падают на чистом venv.

### Шаг 1. Backlog Фазы 2: корреляция с BTC
`signal_generator/filters/correlation.py` использует `abs(corr)`. При отрицательной корреляции «по тренду BTC» и «против» меняются местами. Исправь: учитывай знак корреляции, для отрицательной корреляции ожидаемое направление актива обратно тренду BTC. Тесты на положительную, отрицательную и слабую корреляцию. Порог метки `high/medium/low` по модулю оставь, но в карточку и в признаки пиши знаковое значение.

### Шаг 2. Чистая функция анализа
Вынеси из `MarketScanner.analyze_symbol` чистую функцию без I/O:
```
analyze_frame(df_15m, df_1h, df_4h, ctx: AnalysisContext) -> AnalysisResult | None
```
- `AnalysisContext` содержит `as_of` (UTC, время закрытия последней 15m-свечи) и рыночные данные на этот момент: funding, OI (+ OI 4 ч назад, если есть), сводку ликвидаций (или None), BTC-фрейм и тренд BTC, 24h quote volume.
- Всё, что сейчас зависит от часов (`SessionLiquidityFilter.get_session_adjustment()`, сессия, expiry, день недели), принимает `as_of`.
- На входе только закрытые свечи. Живой путь отрезает текущую незакрытую свечу у 15m/1h/4h. Это меняет поведение в бою, так и задумано: бой и replay должны видеть одно и то же.
- `analyze_symbol` = загрузить данные → собрать ctx → `analyze_frame`.
- `AnalysisResult` дополни всем, что нужно карточке (см. шаг 3): EMA-выравнивание, RSI и его значение 6 баров назад, MACD-гистограмма и её динамика, StochRSI, ATR % и перцентиль, BB width/squeeze, volume/SMA20, OBV-тренд, swing high/low, BOS/CHOCH-уровень, знаковая корреляция с BTC и её окно, тренд BTC 15m/1h, confluences.
- Тест: один и тот же фикстурный набор свечей через живой путь (с замоканной биржей) и через `analyze_frame` даёт одинаковый результат.

### Шаг 3. `render_card` (card_v1)
`shared/src/shared/cards/card_v1.py`:
```
SCHEMA_VERSION = "card_v1"
render_card(inputs: CardInputs, news: NewsSnapshot | None, regime: SentimentSnapshot | None) -> str
```
- `CardInputs` — сериализуемый снимок (dataclass ↔ dict/JSON) всех значений, нужных карточке, взятых из `AnalysisResult` + ctx. **Карточка строится только из `CardInputs`**, а не из живых объектов. Тогда её можно пересобрать из БД без повторного анализа.
- Секции, их порядок, заголовки и шаблоны строк — **точно как в разделе 3 контракта**: SETUP, TREND, MOMENTUM, VOLATILITY, VOLUME, MARKET STRUCTURE, DERIVATIVES, BTC CONTEXT, SCORE, NEWS (last 24h), MARKET SENTIMENT. Пустая секция выводится явно, никогда не пропускается.
- Если значения нет (например, ликвидации или OI в replay), строка остаётся на месте со словами `not available`, а не пропадает. Строку `No news data available for this period.` для NEWS и MARKET SENTIMENT используй ровно как в контракте.
- Округление по правилам контракта: цена — с точностью tick size символа (возьми из exchange info, в replay — из закэшированного exchange info), проценты — 2 знака, индикаторы — целое или 1 знак. Время в SETUP — в `TRADING_TIMEZONE` с днём недели.
- В карточку не попадают: решение, confidence-порог, вероятности Nimble, selector_score, reject_reason, любые метки.
- Лимит 2 000 токенов: если не влезает, обрезай новости целыми строками, самые старые первыми. Токены считай простым приближением, константу и метод опиши в коде.
- Тесты:
  - golden-файл `tests/data/card_v1_golden.txt` для фиксированных `CardInputs` + новости. Тест сравнивает побайтно;
  - тот же `CardInputs` без новостей (replay) — те же 11 заголовков в том же порядке;
  - **тест «бой = replay»:** одинаковые свечи через живой путь и через replay-путь дают побайтно одинаковую карточку (без новостей с обеих сторон);
  - тест, что в карточке нет запрещённых слов/полей (approved, selector, probability, reject).

### Шаг 4. Хранение карточки и миграция
Миграция `007_cards_and_labels`:
- `trade_signals`: `card_schema_version TEXT`, `card_inputs JSONB`, `card_text TEXT`, `news_snapshot JSONB` (сырые новости и сентимент, как пришли, с метками времени), `signal_ts TIMESTAMPTZ` (= `as_of`).
- `signal_outcomes`: `r_multiple FLOAT`, `mfe_r FLOAT`, `mae_r FLOAT`, `bars_to_outcome INT`, `horizon_hours INT`, `ambiguous_bar BOOL`, `fees_r FLOAT`.
- Новая таблица `replay_candidates` (не трогает боевые таблицы): `id`, `run_id`, `n`, `symbol`, `direction`, `signal_ts`, `entry/sl/tp/rr`, `confidence`, `technical_score`, `card_schema_version`, `card_inputs JSONB`, `card_text TEXT`, все поля метки как в outcomes, `created_at`. Уникальность `(run_id, n)`, индексы по `signal_ts` и `(symbol, signal_ts)`.
- И таблица `replay_runs`: `run_id`, параметры (период, вселенная символов, версия кода `git rev-parse HEAD`, схема карточки), статус, счётчики.
- После миграции `alembic check` чистый (как в Фазе 0).

### Шаг 5. Живой путь: карточка в бою
- signal-generator кладёт `card_inputs` и `signal_ts` в `signal.raw` и в `TradeSignal`.
- news-filter переводится в режим **collect** (`NEWS_FILTER_MODE=collect`, по умолчанию `collect`; старое поведение — `decide`):
  - собирает новости и Fear&Greed, как сейчас, но только с метками времени ≤ `signal_ts`;
  - сохраняет `news_snapshot`, вызывает `render_card`, сохраняет `card_text` и `card_schema_version`;
  - **Nimble не вызывается** (`NIMBLE_ENABLED=false` по умолчанию), `news_block` всегда false, `news_bypassed` на размер позиции не влияет. Код Nimble не удаляй, он понадобится в Фазе 6.
- selector-заглушка: в collect-режиме не отклоняет по `news_block` и не режет size_factor. Решение пока «брать всё»: `decision_source="auto"`, `selector_model_version="stub"`.
- Если источник новостей недоступен, карточка всё равно рендерится, секция NEWS явно сообщает об отсутствии данных, сигнал идёт дальше.
- Тест: сигнал из e2e-фикстуры получает в БД `card_text`, равный `render_card(card_inputs, news_snapshot, ...)`.

### Шаг 6. Разметка исходов (backlog Фазы 2)
Одна чистая функция в shared, например `shared/labeling.py`:
```
label_outcome(direction, entry, sl, tp, atr, bars_after: DataFrame, horizon_hours, fees) -> OutcomeLabel
```
- Окно — от первой 15m-свечи **после** `signal_ts` до `signal_ts + horizon_hours` (по умолчанию 4).
- Симулирует сопровождение позиции как `order_executor/position_manager.py`: TP1 50 % на 1R с переносом SL в безубыток, TP2 30 % на 2R с включением трейлинга, трейлинг 1.0·ATR от экстремума, полный TP/SL. Параметры — константы в одном месте; position_manager берёт их оттуда же, если это не меняет его поведение. Логику самого position_manager не меняй.
- Если в одном баре задеты и стоп, и цель, считай, что первым сработал стоп (консервативно) и ставь `ambiguous_bar=true`.
- `outcome`: `tp_hit` — полный TP раньше SL; `sl_hit` — SL (включая безубыток и трейлинг) раньше TP; `neutral` — ни того ни другого до конца окна. Остаток позиции в `neutral` закрывается по close последнего бара окна, это входит в `r_multiple`.
- `r_multiple` — реализованный R с учётом частичных фиксаций, **без комиссий**. Комиссии считай отдельно в `fees_r` (taker 0.05 % на вход и на каждый выход, константа в конфиге). `mfe_r` / `mae_r` — экстремумы в R за окно, `bars_to_outcome` — номер бара исхода (для neutral — длина окна).
- Правило дрейфа > 0.5 % убрать полностью.
- signal-tracker использует эту функцию для **всех** сигналов, прошедших сканер: PENDING/EXPIRED, REJECTED (любая причина), APPROVED и **EXECUTED** (сейчас EXECUTED не размечается — это баг). Размечать только когда `signal_ts + horizon` уже в прошлом.
- Квадранты `missed_opportunity` / `correct_rejection` (backlog): учитывать только отказы по решению selector. Отказы с `reject_reason` `paused`, `news_block`, от риск-менеджера и `execution_error` идут в отдельный квадрант `not_decided`.
- Тесты на синтетических барах: чистый TP, чистый SL, TP1 → безубыток → стоп (R ≈ +0.5), TP1+TP2+трейлинг, neutral с закрытием по close, ambiguous bar, short-зеркала, отсутствие заглядывания (бар, открытый до `signal_ts`, не участвует).

### Шаг 7. Replay-движок
`services/signal-generator/src/signal_generator/replay/` + CLI `python -m signal_generator.replay run --from 2026-01-01 --to <вчера> [--symbols ...] [--workers N]`.
- **Данные.** Исторические 15m/1h/4h свечи Binance USD-M и история funding. Источник выбери сам: REST с пагинацией или `data.binance.vision`. Кэшируй на диск (parquet) вне репо, путь в конфиге `REPLAY_DATA_DIR`. Ключи API не нужны. Только чтение публичных данных.
- **Вселенная символов без заглядывания.** Не бери сегодняшний топ-50, это смещение выжившего. Топ-50 USDT-перпетуалов определяй по quote volume за 30 дней до начала каждого календарного месяца replay, по историческим свечам. Список по месяцам сохраняй в `replay_runs`.
- **Прогон.** Для каждого символа шаг 15 минут, на каждом шаге `analyze_frame` по окнам, кончающимся на `as_of`. Затем те же отсевы, что в бою (confidence, сессия по `as_of`, choppy и т. д.).
- **Дедупликация как в бою.** Пока по символу есть «активный» сигнал (живой аналог — pending до expiry или открытая позиция), новый не создаётся. В replay активный = до наступления исхода или конца горизонта. Правило опиши в docs.
- **Что недоступно исторически** (ликвидации, OI старше ~30 дней, новости, Fear&Greed): в ctx None, в карточке `not available` / `No news data available for this period.` Перечисли это в отчёте.
- Для каждого кандидата: `CardInputs` → `render_card(..., news=None, regime=None)` → `label_outcome` по барам после `as_of` → запись в `replay_candidates`.
- Производительность: распараллель по символам (процессы), сделай возобновление прерванного прогона (`run_id` + последний обработанный `as_of` по символу). Перед полным прогоном замерь скорость на 1 символе × 1 месяц и напиши оценку в отчёт.
- `decision` для replay: Фаза 3 ещё не выбрала порог, поэтому в экспорте `{"source": "none", "confidence": <x>, "approved": null, "reason": "no_rule_yet"}`. Запиши это в «Отклонения от контракта».
- Тесты: на синтетической истории replay не видит будущий бар (тест, который падает, если в окно попадает бар с `close_time > as_of`); дедупликация; возобновление; детерминизм (два прогона дают одинаковые карточки и метки).

### Шаг 8. Экспорт JSONL
`GET /api/v1/dataset/export?from=&to=&source=replay|live|all[&run_id=]` → потоковый JSONL **ровно по разделу 1 контракта**.
- `id`: `live:{signal_id}` / `replay:{run_id}:{n}`. `context` = сохранённый `card_text`. `questions.tp_hit` с текстом инструкции из контракта дословно.
- `labels`: `tp_hit` = true/false/null (neutral → null), `outcome`, `r_multiple`, `mfe_r`, `mae_r`, `bars_to_outcome`.
- `news_present`: были ли новости в карточке (replay — всегда false).
- Экспортируются только строки с меткой. Порядок — по `signal_ts`, без перемешивания, без split.
- Плюс CLI `python -m api_gateway.dataset_export --out <файл> ...` с тем же кодом (одна функция сериализации), чтобы выгрузить большой файл без HTTP.
- Тесты: каждая строка валидна по схеме контракта (сделай JSON Schema в `tests/data/dataset_v1.schema.json` по контракту), `decision` не протекает в `context`, порядок по времени, neutral → `tp_hit=null`.

### Шаг 9. Прогон и выдача датасета
1. Полный replay за 2026-01-01 … вчера. Цель ≥ 20 000 размеченных карточек. Если не набирается, **не ослабляй фильтры сканера** — запиши фактическое число и причину в отчёт.
2. Подними стек в compose (`DRY_RUN=true`) и дай ему поработать: в экспорте должны быть живые карточки за текущий день (хотя бы несколько с метками; если горизонт ещё не прошёл, покажи строки без меток в БД и объясни).
3. Выгрузи `dataset_2026-01-01_<to>_v1.jsonl` (replay + live) в `/home/arendator/workspace/repos/nimble-training/data/incoming/`. В тот репозиторий **ничего не коммить** (data/ там в .gitignore), только положи файл. Рядом положи `<имя>.manifest.json`: число строк по source/outcome, период, run_id, sha256 файла, git-коммит trading-bot.

### Шаг 10. Документация
`docs/training/card-v1-notes.md` (как строится карточка, источники значений, что `not available` в replay), обнови `docs/signal-tracker.md`, `docs/news-filter.md` (collect-режим), `docs/selector.md`, `docs/architecture.md`, `docs/development.md` (replay CLI, экспорт). В `docs/REVIEW_BACKLOG.md` **не пиши**, это делаю я.

## Нельзя
- `DRY_RUN=false`, реальные ключи, ордера, helm/kubectl, боевая БД.
- Менять `docs/training/dataset-contract.md` и формат карточки/JSONL.
- Использовать данные до Фазы 0 (старые сигналы, trader_actions).
- Менять логику `risk_manager.py` и поведение `position_manager.py`.
- Начинать Фазу 3: никакого порога решения, LightGBM, анализа корзин confidence.
- Ослаблять фильтры сканера ради числа примеров.

## Готово, когда (из ROADMAP)
- экспорт отдаёт ≥ 20 000 replay-карточек с метками и живые карточки за текущий день;
- карточка в бою и в replay побайтно совпадают по структуре (тест шага 3);
- первый файл датасета лежит в `nimble-training/data/incoming/` с манифестом;
- пункты backlog «Фаза 2» закрыты (корреляция, разметка, квадранты) — с номерами коммитов в отчёте;
- `pytest` зелёный, `alembic check` чистый.

## Отчёт
```
СОСТОЯНИЕ: последний коммит, тесты (команда и итог), alembic check
КОММИТЫ: git log --oneline <первый коммит фазы>^..HEAD
ПО ШАГАМ 0–10: сделано / частично / нет, как проверено
REPLAY: период, вселенная, время прогона, число кандидатов, распределение outcome (tp/sl/neutral), доля ambiguous_bar, средний r_multiple и fees_r
ДАТАСЕТ: путь к файлу, манифест, число строк live/replay
ОТКЛОНЕНИЯ ОТ КОНТРАКТА: каждое — что, почему, что сделано вместо
ЧТО НЕДОСТУПНО В REPLAY: список полей карточки с not available
НЕ ПРОВЕРЕНО / РИСКИ / ВОПРОСЫ
```
