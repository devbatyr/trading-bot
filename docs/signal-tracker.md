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

1. Загрузка из базы данных сигналов в статусах `pending`, `approved`, `rejected` или `expired`, у которых еще не зафиксирован исход (`SignalOutcome`).
2. Запрос исторических минутных свечей с момента формирования сигнала.
3. Проверка пробития ценовых уровней:
   - Достигла ли цена уровня Take Profit?
   - Достигла ли цена уровня Stop Loss?
   - Если затронуты оба уровня, определяется, какая свеча (или High/Low внутри бара) была первой.
4. Определение финального статуса:
   - `tp_hit` — зафиксирована прибыль.
   - `sl_hit` — зафиксирован убыток.
   - `neutral` — цена за время действия сигнала не коснулась ни TP, ни SL, отклонение составило $< 0.5\%$.
5. Запись результатов в таблицу `signal_outcomes` (максимальная потенциальная прибыль `max_profit_pct`, максимальная просадка `max_loss_pct`).
6. Публикация события `signals.resolved` в Telegram.

---

## Контур обратной связи на исходах (Outcome-Based Feedback Loop)

Модуль классифицирует каждый сигнал по 4 квадрантам: «был ли сигнал выбран» × «фактический исход». «Выбран» — сигнал
в статусе `approved`/`executed` (автоматический выбор селектором, `decision_source=auto`; ручных решений в боевом контуре нет)
либо с записью `signal_approved` в `trader_actions` (аварийный override). «Не выбран» — `rejected`/`expired`.

| Квадрант | Решение | Фактический исход | Интерпретация |
|----------|---------|-------------------|---------------|
| **True Positive (TP)** | Выбран | Take Profit | Успешная сделка в плюс |
| **False Positive (FP)** | Выбран | Stop Loss | Ложный сигнал, убыточная сделка |
| **Missed Opportunity** | Отклонён | Take Profit | Упущенная прибыль из-за фильтра |
| **Correct Rejection** | Отклонён | Stop Loss | Фильтр спас депозит от убытка |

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
