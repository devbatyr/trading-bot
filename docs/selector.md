# Selector Service

Выбирает, какие из оценённых кандидатов уходят на исполнение. Решение принимает сервис, а не человек.

> **Статус (Фаза 0): заглушка.** Нет модели, нет ранжирования: выбираются все кандидаты. Настоящий селектор
> (буферизация по `scan_id`, бейзлайны B0–B3, LightGBM) — Фаза 3 в `ROADMAP.md`.

---

## Запуск сервиса

```bash
cd services/selector
pip install -e .
python -m selector.main
```

Docker: `docker build -t trading/selector:latest -f services/selector/Dockerfile .`

---

## Структура

```
services/selector/src/selector/
├── main.py       # Точка входа, подписка на signal.scored, metrics-сервер (порт 8016)
├── config.py     # Конфигурация сервиса
└── consumer.py   # signal.scored -> запись аудита в TradeSignal -> signal.selected
```

---

## Поток

```
signal.scored  ──►  selector  ──►  signal.selected  ──►  order-executor (risk_manager — последний фильтр)
                       │
                       └─ TradeSignal.selector_score / selector_rank / selector_model_version / decision_source
```

`signal.selected` (`SignalSelectedEvent`) в Фазе 0:

| Поле | Значение |
|------|----------|
| `decision_source` | `auto` |
| `selector_model_version` | `stub` |
| `selector_score`, `selector_rank` | `null` |
| `size_factor` | `1.0` |

Команда Telegram `/selector` показывает статус «stub».

---

## События RabbitMQ

**Потребляемые:** `signal.scored`. **Публикуемые:** `signal.selected`.

(`signal.rejected` с `rejected_by="selector"` появится вместе с реальной моделью в Фазе 3.)
