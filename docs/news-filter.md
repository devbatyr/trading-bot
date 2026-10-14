# News-Filter Service

Микросервис новостных признаков для торговых сигналов. Бывший `llm-filter`: генеративный анализ (Ollama/Qwen), грейды A/B/C
и промпты удалены (см. `ROADMAP.md`, принцип 2 — «ничего не генерирует текст в критическом пути»).

> **Статус (Фаза 0): сквозной сервис.** Модель новостей (Nimble) подключается в Фазе 1. Сейчас каждый кандидат
> проходит дальше с `news_features = {"status": "unavailable"}` и `news_bypassed = true`.

---

## Запуск сервиса

### Локальная разработка
```bash
cd services/news-filter
pip install -e .
python -m news_filter.main
```

### Docker
```bash
docker build -t trading/news-filter:latest -f services/news-filter/Dockerfile .
docker run --env-file .env trading/news-filter:latest
```

---

## Архитектура сервиса

```
services/news-filter/src/news_filter/
├── main.py                # Точка входа, подписка на signal.raw, metrics-сервер (порт 8015)
├── config.py              # Конфигурация сервиса (наследует shared.config.Config)
├── consumer.py            # signal.raw -> news_features -> signal.scored (Фаза 0: заглушка "unavailable")
└── enrichment.py          # Источники новостей: Fear & Greed, Binance announcements (CryptoPanic) — задел для Фазы 1
```

`enrichment.py` сохранён намеренно: в Фазе 1 его данные превращаются в текстовый контекст для Nimble. В Фазе 0 он не вызывается.

---

## Поток

```
signal.raw  ──►  news-filter  ──►  signal.scored
                   │
                   └─ запись TradeSignal.news_features (JSONB)
```

`signal.scored` (`SignalScoredEvent`) повторяет технические поля `signal.raw` и добавляет:

| Поле | Значение сейчас |
|------|-----------------|
| `news_features` | `{"status": "unavailable"}` |
| `news_bypassed` | `true` |
| `scan_id` | проброшен из `signal.raw` (по нему `selector` будет группировать кандидатов скана) |

---

## Мониторинг и метрики (Prometheus)

Сервис открывает HTTP порт **`8015`**:
- `trading_news_filter_duration_seconds` — гистограмма времени обработки сигнала.
- `trading_news_bypassed_total{reason}` — сигналы, пропущенные без новостных признаков (`reason="no_news_model"`).

Дашборд Grafana: **News Filter** (`uid: news-filter`).

---

## События RabbitMQ

**Потребляемые:**
- `signal.raw` — кандидат от `signal-generator`.

**Публикуемые:**
- `signal.scored` — кандидат с новостными признаками, поступает в `selector`.
