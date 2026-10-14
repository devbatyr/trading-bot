# LLM-Filter Service

Микросервис валидации и интеллектуального обогащения торговых сигналов с помощью локальной большой языковой модели (Ollama), анализа макро-сентимента и новостного фона.

---

## Запуск сервиса

### Локальная разработка
```bash
cd services/llm-filter
pip install -e .
python -m llm_filter.main
```

### Docker
```bash
docker build -t trading/llm-filter:latest -f services/llm-filter/Dockerfile .
docker run --env-file .env trading/llm-filter:latest
```

---

## Архитектура сервиса

```
services/llm-filter/src/llm_filter/
├── main.py                # Точка входа, запуск consumer и metrics-сервера (порт 8015)
├── config.py              # Конфигурация URL Ollama, таймаутов и API ключей
├── consumer.py            # Обработчик очереди signal.raw
├── ollama_client.py       # Асинхронный клиент Ollama с JSON-валидацией
├── prompt_builder.py      # Генератор промпта старшего деривативного трейдера
└── enrichment/
    ├── cryptopanic.py     # Парсер новостного фона с CryptoPanic API
    └── fear_greed.py      # Загрузчик индекса страха и жадности (Fear & Greed Index)
```

---

## Интеграция с Ollama (`qwen3.5:9b`)

### Аппаратная платформа
- Выделенный сервер инференса: **AMD Ryzen 5 5600, 32GB RAM, 12GB VRAM**.
- Модель: `qwen3.5:9b`.
- Время генерации ответа: 2–4 секунды.
- Сетевой доступ: `http://llm-server:11434`.

### Строгий структурированный вывод (JSON Schema)
Модель опрашивается в нативном режиме `format: "json"`. Ответ валидируется в строгую Pydantic-модель:
```python
class LLMAnalysisResponse(BaseModel):
    quality_score: int = Field(ge=1, le=10)
    recommendation: Literal["APPROVE", "REJECT", "ADJUST"]
    confidence_adjustment: int = Field(ge=-20, le=20)
    adjusted_sl: float | None = None
    adjusted_tp: float | None = None
    reasoning: str
    risks: list[str]
    tags: list[str]
```
В случае некорректного формата JSON выполняется до 2 повторных попыток с исправленным запросом.

---

## Система грейдирования сигналов

На основе оценки `quality_score` (1–10) сигналу присваивается грейд:
- 🟢 **Grade A (8–10):** Сильный сетап с высокой вероятностью успеха. Карточка содержит подробное резюме, список тегов и рекомендацию к исполнению.
- 🟡 **Grade B (5–7):** Стандартный рабочий сетап. Отправляется на ручное подтверждение трейдеру.
- 🔴 **Grade C (1–4):** Слабый сетап. Фильтруется и не спамит пользователя в Telegram (логируется в БД).

---

## Отказоустойчивость: Fallback Passthrough (Bypass)

Если сервер Ollama выключен, перезагружается или превышен таймаут:
1. **Таймауты:** основной таймаут — 15 секунд, повторная попытка — 10 секунд.
2. **Режим Bypass:** при недоступности Ollama сигнал **не теряется**, а мгновенно пропускается дальше:
   - Выставляется флаг: `llm_bypassed = True`.
   - В карточку Telegram добавляется бейдж: `⚠️ LLM offline — raw signal`.
   - Сервис сохраняет 100% непрерывность торгового пайплайна.
3. Фоновый опрос (`GET /api/tags`) каждые 60 секунд проверяет доступность хоста.

---

## Семантическое кэширование в Redis

Для снижения нагрузки на GPU применяется 30-минутное кэширование вердиктов:
- **Ключ:** `llm_cache:{symbol}:{direction}:{round_to_30m}`.
- Если по активу в том же направлении анализ уже проводился менее 30 минут назад — вердикт отдается из кэша за 1 мс.

---

## Обогащение новостями и макро-сентиментом

В системный промпт LLM автоматически добавляется контекст:
1. **CryptoPanic API:** последние заголовки новостей по тикеру монеты за последние 12 часов.
2. **Fear & Greed Index:** текущее числовое значение и статус рынка (Extreme Fear / Neutral / Greed), кэшируемое на 6 часов.
3. **Листинги/делистинги Binance:** при обнаружении критических негативных новостей модель автоматически снижает скор или выставляет `REJECT`.

---

## Мониторинг и метрики (Prometheus)

Сервис открывает HTTP порт **`8015`**:
- `trading_llm_request_duration_seconds` — гистограмма времени инференса нейросети.
- `trading_llm_requests_total` — счетчик запросов (по статусам `success`, `cached`, `bypassed`, `error`).
- `trading_llm_grade_distribution` — распределение присвоенных грейдов (A, B, C).

---

## События RabbitMQ

**Потребляемые:**
- `signal.raw` — сырой технический сигнал от `signal-generator`.

**Публикуемые:**
- `signal.created` — обогащенный и валидированный сигнал, поступающий в `telegram-bot`.
