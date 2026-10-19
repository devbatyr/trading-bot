# Signal Tracker Service

Сервис автоматической резолюции истёкших торговых сигналов, оценки их финансовых исходов и ведения матрицы обратной связи (Outcome-Based Feedback Loop).

---

## Запуск сервиса

### Локальная разработка
```bash
cd services/signal-tracker
pip install -e .
python -m signal_tracker.main
```

### Docker
```bash
docker build -t trading/signal-tracker:latest -f services/signal-tracker/Dockerfile .
docker run --env-file .env trading/signal-tracker:latest
```

---

## Архитектура сервиса

```
services/signal-tracker/src/signal_tracker/
├── main.py                # Точка входа, запуск consumer и metrics-сервера (порт 8013)
├── config.py              # Конфигурация окна резолюции
├── consumer.py            # Обработчик очереди trigger.resolve
├── resolver.py            # Алгоритм проверки достижения TP/SL по свечам
└── learning_feedback.py   # Контур обратной связи и матрица исходов
```

---

## Алгоритм резолюции сигналов

Размечаются **все** сигналы, прошедшие сканер, независимо от их дальнейшей судьбы: `pending`, `expired`, `rejected` (любая причина), `approved` и `executed`. Разметка делается функцией `shared.labeling.label_outcome` — той же, что использует replay, поэтому метки боевых и исторических сигналов означают одно и то же.

1. Выбираются сигналы без `SignalOutcome`, у которых есть `signal_ts` и `signal_ts + горизонт` (`SIGNAL_TRACKING_WINDOW_HOURS`, 4 ч) уже в прошлом. Старые сигналы без `signal_ts` не размечаются.
2. Загружаются 15m-свечи, **открывшиеся не раньше `signal_ts`** и до конца горизонта. Если окно неполное — сигнал ждёт следующего прогона.
3. Симулируется сопровождение позиции как в `order_executor/position_manager.py` (константы общие, `shared/labeling.py`): TP1 50 % на +1R с переносом стопа в безубыток; TP2 30 % на +2R; трейлинг 1.0·ATR (включается после TP2 или при +1.5R); полный TP по уровню сигнала; стоп — начальный, безубыток или трейлинг.
4. Если в одном баре достижимы и стоп, и цель — берётся стоп (консервативно), `ambiguous_bar = true`.
5. Итог:
   - `tp_hit` — полный TP достигнут раньше любого стопа;
   - `sl_hit` — сработал стоп (в том числе безубыток или трейлинг — поэтому `sl_hit` может иметь `r_multiple > 0`);
   - `neutral` — ни то ни другое до конца окна; остаток закрывается по close последнего бара (входит в `r_multiple`).
   Правило «дрейф > 0.5 % = tp/sl» удалено.
6. В `signal_outcomes` пишутся `r_multiple` (без комиссий), `fees_r` (taker 0.05 % на вход и каждый выход, `TAKER_FEE_RATE`; чистый R = `r_multiple − fees_r`), `mfe_r`/`mae_r` (пока позиция открыта), `bars_to_outcome`, `horizon_hours`, `ambiguous_bar`, а также прежние `max_profit_pct`/`max_loss_pct`.
7. Публикация события `signals.resolved` в Telegram.

Допущения разметки: исполнение точно по уровням (без проскальзывания), ATR берётся на момент сигнала (live-менеджер пересчитывает его на каждом шаге), цены — High/Low 15m-баров вместо 10-секундных тиков.

---

## Контур обратной связи на исходах (Outcome-Based Feedback Loop)

Модуль классифицирует каждый сигнал по 4 квадрантам: «был ли сигнал выбран» × «фактический исход». «Выбран» — сигнал
в статусе `approved`/`executed` (автоматический выбор селектором, `decision_source=auto`; ручных решений в боевом контуре нет)
либо с записью `signal_approved` в `trader_actions` (аварийный override). «Не выбран» — отказ **по решению селектора** (`reject_reason` начинается с `selector`). Отказы по другим причинам (`paused`, `news_block`, риск-менеджер, `execution_error`, ручной override) и истёкшие сигналы идут в отдельный квадрант `not_decided` и в `missed_opportunity` / `correct_rejection` не попадают.

| Квадрант | Решение | Фактический исход | Интерпретация |
|----------|---------|-------------------|---------------|
| **True Positive (TP)** | Выбран | Take Profit | Успешная сделка в плюс |
| **False Positive (FP)** | Выбран | Stop Loss | Ложный сигнал, убыточная сделка |
| **Missed Opportunity** | Отклонён | Take Profit | Упущенная прибыль из-за фильтра |
| **Correct Rejection** | Отклонён | Stop Loss | Фильтр спас депозит от убытка |
| **Not decided** | Отказ не по решению селектора / истёк | любой | В метриках решений не участвует |

Результаты классификации используются для анализа эффективности селектора и калибровки порогов в `signal-generator`.

---

## Мониторинг и метрики (Prometheus)

Сервис открывает HTTP порт **`8013`**:
- `trading_winrate_ratio` — текущий расчетный винрейт стратегии.
- `trading_signals_resolved_total` — счетчик разрешенных сигналов по типам исходов (`tp_hit`, `sl_hit`, `neutral`).

---

## События RabbitMQ

**Публикуемые:**
- `signals.resolved` — сводка результатов резолюции для Telegram-бота.

**Потребляемые:**
- `trigger.resolve` — периодический триггер проверки от `signal-generator`.
