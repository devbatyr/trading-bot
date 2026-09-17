# 🧠 Trading Platform Evolution Plan
## Аудит, идеи и план развития

> **Статус:** ФОРМИРОВАНИЕ ИДЕЙ — обсуждаем, правим, дополняем  
> **Дата:** 2026-09-17  
> **Контекст:** Глубокий аудит всех 6 микросервисов, shared-библиотеки, документации и k8s-инфраструктуры

---

## Содержание

1. [Часть I — АУДИТ: Найденные баги и слабые места](#часть-i--аудит-найденные-баги-и-слабые-места)
2. [Часть II — УЛУЧШЕНИЕ АЛГОРИТМА СКАНЕРА](#часть-ii--улучшение-алгоритма-сканера)
3. [Часть III — LLM-ФИЛЬТР: Умная прослойка](#часть-iii--llm-фильтр-умная-прослойка)
4. [Часть IV — ADAPTIVE LEARNING: Обучение на действиях трейдера](#часть-iv--adaptive-learning-обучение-на-действиях-трейдера)
5. [Часть V — ДОПОЛНИТЕЛЬНЫЕ ИДЕИ](#часть-v--дополнительные-идеи)
6. [Часть VI — ПРИОРИТИЗАЦИЯ И ROADMAP](#часть-vi--приоритизация-и-roadmap)

---

## Часть I — АУДИТ: Найденные баги и слабые места

Прежде чем добавлять новое — нужно починить фундамент. Ниже 12 критических и важных проблем, найденных при построчном ревью кодовой базы.

### 🔴 Критические баги

#### 1. WebSocket НЕ работает — цены не попадают в Redis
- **Где:** `websocket-service/client.py:39-41`
- **Суть:** При подключении к combined stream Binance оборачивает payload в `{"stream": "...", "data": {...}}`. Код проверяет `data.get("e") == "24hrTicker"` на верхнем уровне, где ключа `"e"` нет. Реальные цены **никогда не записываются** в Redis.
- **Влияние:** Весь WebSocket-сервис бесполезен. Все сервисы, которые могли бы использовать real-time цены, не получают данные.

#### 2. Баг временных зон в `calculate_expires_at` — сигналы живут до 23:00 Алматы
- **Где:** `session.py:96-109`
- **Суть:** `datetime.utcnow()` подставляется как `created_at`, а потом час окончания заменяется на `18` (из конфига для Алматы UTC+5). Получается `18:00 UTC = 23:00 Almaty`. Сигналы не экспирируются в конце рабочего дня, а остаются активными глубокой ночью.

#### 3. TypeError при ручном переключении режима с часовым поясом
- **Где:** `session.py:56-57`
- **Суть:** `fromisoformat()` из API/Telegram может вернуть offset-aware datetime. Сравнение с `datetime.utcnow()` (naive) выбрасывает `TypeError`. Ручное управление режимами может упасть.

#### 4. Хардкод `signal_id=0` при закрытии позиции
- **Где:** `order-executor/consumer.py:70`
- **Суть:** В `TradeClosedEvent` передается `signal_id=0` вместо реального `trade.signal_id`. Ломает аналитику и трекинг связи сделка→сигнал.

#### 5. Невалидные статусы outcome (`"positive"`, `"negative"`)
- **Где:** `signal-tracker/resolver.py:165-167`
- **Суть:** Резолвер возвращает строки `"positive"` и `"negative"`, которых нет в Enum `SignalOutcomeStatus`. В статистике они молча падают в bucket `"neutral"`, искажая win-rate.

### 🟡 Важные алгоритмические проблемы

#### 6. Штраф BTC-корреляции без учета направления
- **Где:** `scanner.py:429-434`
- **Суть:** Любой актив с высокой корреляцией штрафуется на -5 к confidence, **даже если BTC движется в нужную сторону**. BTCUSDT штрафует сам себя всегда. Абсурд.

#### 7. Направление сделки определяется примитивно (2 индикатора из 7+)
- **Где:** `scanner.py:295-309`
- **Суть:** Направление (long/short) определяется только по RSI и MACD (2 условия). EMA-тренд, Bollinger Bands, объемы, структура рынка — игнорируются. При `score == 0` всегда принудительно ставится `short`. При RSI 55-65 (здоровый тренд) алгоритм тянет в шорт, создавая противоречие с бычьим скорингом.

#### 8. Хардкод 15 тикеров вместо динамического сканирования
- **Где:** `scanner.py:74-80`
- **Суть:** Метод `get_top_volume_symbols` возвращает захардкоженный список из 15 монет. Параметры `min_volume_24h` и `max_symbols_to_scan` из конфига не используются. Все альткоины со всплесками объема невидимы.

#### 9. Фиксированный порог ликвидаций $1M не масштабируется
- **Где:** `scanner.py:413, 417`
- **Суть:** Для BTC $1M — это шум. Для ATOM — нереальная цифра. Порог должен быть относительным (% от среднего объема). В dry_run ликвидации всегда `[]`.

#### 10. Дубликаты сигналов при открытой позиции
- **Где:** `scanner.py:524-531`
- **Суть:** Проверка дубликата только по `status == PENDING`. Если сигнал уже `APPROVED`/`EXECUTED` — через 15 минут создастся новый pending по той же паре.

#### 11. Синхронные HTTP-запросы блокируют asyncio Event Loop
- **Где:** `scanner.py:463-517`, `api-gateway/routers/positions.py:87`, `account.py:44`
- **Суть:** `BinanceFuturesClient` использует синхронный `python-binance`. ~105 блокирующих запросов подряд на скан (15 символов × 7 запросов) замораживают main thread на 5-15 секунд, убивая heartbeat RabbitMQ.

#### 12. Отсутствие аудит-лога действий трейдера
- **Где:** Вся архитектура
- **Суть:** Нет `rejected_at`, нет `reject_reason`, нет `telegram_user_id`, нет `manually_closed` флага, нет таблицы журнала аудита. Невозможно построить ML-модель обучения на действиях, если действия толком не записываются.

---

## Часть II — УЛУЧШЕНИЕ АЛГОРИТМА СКАНЕРА

### Проблема сейчас
Сканер генерирует слишком много шума из-за:
- Примитивного скоринга (линейная сумма баллов без взвешивания)
- Направление определяется только по 2 из 7+ индикаторов
- Нет учета рыночного контекста (волатильность, объемные кластеры, время суток)
- Нет фильтрации по качеству сетапа (паттерн, конфлуенция)

### Идея 2.1 — Мульти-фактор скоринг с взвешиванием

Вместо линейного `+20 / -20` — **weighted scoring engine** с категоризацией факторов:

```
ИТОГОВЫЙ СКОР = Σ(weight_i × factor_i) / Σ(weight_i)

Категории факторов:
├── Тренд (вес 30%)
│   ├── EMA alignment 20/50/200
│   ├── Higher TF trend (1h, 4h)
│   └── ADX (сила тренда, сейчас отсутствует)
├── Моментум (вес 25%)
│   ├── RSI + дивергенции
│   ├── MACD гистограмма (не просто пересечение, а динамика)
│   └── Stochastic RSI (отсутствует)
├── Волатильность (вес 15%)
│   ├── ATR percentile (текущий ATR vs исторический)
│   ├── Bollinger Band width
│   └── Squeeze indicator (отсутствует)
├── Объем (вес 15%)
│   ├── Volume vs SMA(20) ratio
│   ├── OBV тренд (отсутствует)
│   └── Delta volume / CVD (отсутствует, но ВАЖНО)
└── Микроструктура (вес 15%)
    ├── BOS / CHOCH
    ├── Funding rate
    ├── OI change
    └── Ликвидационные данные
```

**Зачем:** Каждый фактор нормализуется в [0, 1] и умножается на свой вес. Это устраняет проблему, когда один индикатор перебивает все остальные. Появляется возможность тюнить веса на исторических данных.

### Идея 2.2 — Confluence Score (конфлуенция сигналов)

Считать не просто сумму, а **количество независимых подтверждений**:

```
confluence_count = 0

if ema_alignment_bullish: confluence_count += 1
if rsi_oversold_bounce: confluence_count += 1
if macd_bullish_cross: confluence_count += 1
if volume_above_avg: confluence_count += 1
if htf_trend_aligned: confluence_count += 1
if bos_confirmed: confluence_count += 1
if funding_favorable: confluence_count += 1

# Минимум 4 из 7 для генерации сигнала
if confluence_count < 4:
    return None  # Недостаточно конфлуенции
```

**Зачем:** Даже если каждый фактор по отдельности слабый, 5+ совпавших факторов дают сильный сигнал. Это именно то, как профессиональные трейдеры принимают решения.

### Идея 2.3 — Динамический список тикеров по объемам

Заменить хардкод 15 монет на реальное сканирование:

```
Алгоритм:
1. Получить ВСЕ PERPETUAL пары с Binance Futures
2. Запросить 24h ticker для всех (один API-вызов, не rate-limited)
3. Отфильтровать: volume_24h > порог (адаптивный, percentile-based)
4. Отсортировать по volume и change_24h
5. Взять top-N (30-50) для анализа
6. Добавить "watchlist" избранных тикеров пользователя
```

**Зачем:** Не пропускать альткоины с аномальным объемом — часто именно на них лучшие сетапы.

### Идея 2.4 — Улучшение BOS/CHOCH детекции

Текущая детекция через `argrelextrema(order=3)` ловит шум на 15m. Предложение:

```
1. Multi-timeframe structure:
   - BOS/CHOCH на 1h (основной) + подтверждение на 4h
   - 15m используется только для точки входа

2. Структурная валидация:
   - Требовать цепочку HH + HL для бычьего BOS (не просто first vs last)
   - Фильтровать свинги по минимальной амплитуде: > 0.5 * ATR(14)

3. Order Block зоны (Smart Money Concept):
   - Последняя медвежья свеча перед бычьим BOS = demand zone
   - Последняя бычья свеча перед медвежьим BOS = supply zone
   - Вход при ретесте этих зон = высокая вероятность
```

### Идея 2.5 — Фильтр по времени суток и волатильности

```
Факторы для фильтрации:
├── Время суток:
│   ├── Высокая ликвидность: 09:00-12:00, 15:00-18:00 UTC
│   ├── Средняя: 12:00-15:00 UTC
│   └── Низкая: 21:00-06:00 UTC (выше порог confidence)
├── Волатильность:
│   ├── ATR percentile > 80%: расширить SL, повысить минимальный R:R
│   ├── ATR percentile < 20%: squeeze → ожидание пробоя
│   └── Адаптивный ATR multiplier для SL/TP
└── Режим рынка:
    ├── Trending: momentum стратегии (breakout, continuation)
    ├── Ranging: mean-reversion (BB bounce, RSI extremes)
    └── Choppy: НЕ торговать (повышенный порог confidence)
```

### Идея 2.6 — Паттерны свечей как дополнительный фактор

Добавить распознавание ключевых паттернов через `pandas-ta` или кастомную логику:

```
Reversal Patterns (бонус +5-10 к confidence):
├── Hammer / Inverted Hammer
├── Engulfing (Bullish / Bearish)
├── Morning Star / Evening Star
└── Pin Bar (длинная тень > 2× тело)

Continuation Patterns:
├── Three White Soldiers / Three Black Crows
└── Rising Three Methods

Подтверждающие условия:
├── Паттерн на уровне поддержки/сопротивления
├── Объем выше среднего на ключевой свече
└── Совпадение с BOS/CHOCH
```

---

## Часть III — LLM-ФИЛЬТР: Умная прослойка

### Архитектурная идея

> **Инфраструктура:** Два отдельных сервера:
> - **Trading Server** — 24/7, k3s кластер со всеми микросервисами
> - **LLM Server** — AMD 5600, 32GB RAM, 12GB VRAM, Ollama — работает в режиме торговой сессии (09:00–18:00 Алматы)

Новый микросервис `llm-filter` встраивается между `signal-generator` и `telegram-bot`:

```
                    ┌─────────────────────────────────────────────┐
                    │         TRADING SERVER (24/7, k3s)          │
                    │                                             │
signal-generator    │    ┌──────────────────┐     telegram-bot    │
     │              │    │    llm-filter     │          ▲          │
     │ signal.raw   │    │                  │          │          │
     ▼              │    │ 1. RabbitMQ recv │          │          │
  RabbitMQ ────────────► │ 2. Enrich context│          │          │
                    │    │ 3. Build prompt  │          │          │
                    │    │ 4. Call Ollama ──────────► LLM Server  │
                    │    │ 5. Parse JSON    │  HTTP    (Ollama)   │
                    │    │ 6. Grade A/B/C   │          │          │
                    │    │ 7. Publish ───────────► signal.created │
                    │    └──────────────────┘          │          │
                    └─────────────────────────────────────────────┘

                    ┌─────────────────────────────────────────────┐
                    │     LLM SERVER (AMD 5600 / 32GB / 12GB VRAM)│
                    │                                             │
                    │     Ollama (http://llm-server:11434)        │
                    │     ├── qwen3:14b (основная модель)         │
                    │     ├── deepseek-r1:14b (reasoning backup)  │
                    │     └── qwen3:8b (быстрый fallback)         │
                    │                                             │
                    │     Режим: 09:00–18:00 Алматы (cron)        │
                    │     Autostart: systemd timer / cron          │
                    └─────────────────────────────────────────────┘
```

#### Отказоустойчивость при недоступности LLM-сервера
```
Сценарии:
├── LLM-сервер выключен (ночь / выходные):
│   └── llm-filter пропускает сигнал напрямую в telegram-bot
│       с пометкой "⚠️ LLM offline — raw signal"
├── LLM-сервер перегружен (timeout > 30s):
│   └── Fallback на qwen3:8b (быстрее, помещается в RAM)
│       Если и он не отвечает → пропустить raw
├── Ollama упал:
│   └── Health check каждые 60s, авто-перезапуск через systemd
└── Сеть между серверами недоступна:
    └── Retry 3 раза с backoff, затем raw passthrough
```

### Идея 3.1 — Structured LLM Analysis Prompt

```markdown
### Системный промпт:
Ты — старший трейдер криптовалютных деривативов с 10 годами опыта.
Анализируй торговые сетапы на Binance USDT-M Futures.
Отвечай СТРОГО в JSON-формате.

### Промпт для каждого сигнала:

Проанализируй этот торговый сигнал:

**Инструмент:** {symbol}
**Направление:** {direction}
**Вход:** {entry_price} | **SL:** {stop_loss} | **TP:** {take_profit}
**R:R:** {risk_reward_ratio}
**Confidence Score (алго):** {confidence}

**Технические индикаторы:**
- RSI(14): {rsi}
- MACD: {macd} / Signal: {macd_signal} / Hist: {macd_hist}
- EMA(20): {ema_20} | EMA(50): {ema_50} | EMA(200): {ema_200}
- BB: Upper {bb_upper} | Lower {bb_lower}
- ATR(14): {atr}
- Volume vs SMA(20): {volume_ratio}x

**Контекст:**
- Higher TF Trend: {higher_tf_trend}
- Market Structure: {market_structure} (BOS: {bos}, CHOCH: {choch})
- Funding Rate: {funding_rate} ({funding_annualized}% annualized)
- Open Interest: {open_interest}
- BTC Correlation: {btc_correlation}
- Ликвидации 4h: Long ${long_liq}, Short ${short_liq}

**Оцени по критериям:**
1. Качество сетапа (1-10)
2. Расположение SL (адекватность уровня)
3. R:R привлекательность
4. Риски (перечисли конкретно)
5. Рекомендация: APPROVE / REJECT / ADJUST

Ответ в JSON:
{
  "quality_score": 1-10,
  "recommendation": "APPROVE|REJECT|ADJUST",
  "confidence_adjustment": -20..+20,
  "adjusted_sl": null | float,
  "adjusted_tp": null | float,
  "reasoning": "Краткое обоснование на русском",
  "risks": ["риск1", "риск2"],
  "tags": ["momentum", "reversal", "breakout", ...]
}
```

### Идея 3.2 — Выбор модели для Ollama (12GB VRAM)

> **Железо LLM-сервера:** AMD Ryzen 5 5600, 32GB RAM, GPU 12GB VRAM
> **Уже установлено:** `qwen3.5:9b`, `deepseek-r1:14b`
> **Задача:** Structured JSON output по торговым сигналам, ~15-30 вызовов в час (скан каждые 15 мин × до 5 сигналов)

#### Модели, которые влезают в 12GB VRAM

| Модель | Квантизация | VRAM | Скорость (tok/s) | JSON quality | Рекомендация |
|--------|------------|------|-------------------|-------------|--------------|
| **Qwen3 14B** | Q4_K_M | ~9.5 GB | ~20-25 | ⭐⭐⭐⭐⭐ | 🏆 **ОСНОВНАЯ** |
| **DeepSeek-R1 14B** | Q4_K_M | ~9.5 GB | ~15-20 | ⭐⭐⭐⭐ | 🔬 Для сложного reasoning |
| **Qwen3 8B** | Q5_K_M | ~6.5 GB | ~35-45 | ⭐⭐⭐⭐ | ⚡ Быстрый fallback |
| Gemma 3 12B | Q4_K_M | ~8 GB | ~25-30 | ⭐⭐⭐⭐ | Альтернатива |
| Mistral Nemo 12B | Q4_K_M | ~8 GB | ~25-30 | ⭐⭐⭐ | Хуже для JSON |
| Phi-4 14B | Q4_K_M | ~9.5 GB | ~20-25 | ⭐⭐⭐⭐ | Альтернатива |

#### Рекомендуемый стек (установить на LLM-сервер)

```bash
# Основная модель — лучший structured output в своем классе
ollama pull qwen3:14b

# Уже есть, оставить — пригодится для deep reasoning
# deepseek-r1:14b — когда нужен chain-of-thought анализ

# Быстрый fallback — когда основная модель перегружена
ollama pull qwen3:8b

# Опционально — для A/B тестирования
ollama pull gemma3:12b
```

#### Почему Qwen3 14B — лучший выбор

```
✅ Превосходства:
├── Лучший structured JSON output среди моделей до 14B
├── Отлично понимает русский язык
├── Поддерживает /think mode (включаемый reasoning)
│   └── Можно отключить thinking для скорости: /no_think
├── Хорошо работает с финансовыми данными
├── 9.5 GB VRAM — остается запас для KV-cache
└── ~20-25 tok/s на 12GB VRAM — ответ за 3-5 секунд

⚡ Сценарии использования моделей:
├── Обычный скан (каждые 15 мин):
│   └── Qwen3 14B (/no_think) — быстро, точно
├── Сигнал с confidence > 75% (потенциально A-grade):
│   └── DeepSeek-R1 14B — глубокий reasoning, перепроверка
├── > 3 сигналов в одном скане (очередь):
│   └── Qwen3 8B — быстрее обработать пачку
└── A/B тестирование качества:
    └── Gemma3 12B vs Qwen3 14B — сравнить approve accuracy
```

#### API-контракт (llm-filter → Ollama)

```python
# llm-filter делает HTTP POST к Ollama
import httpx

OLLAMA_URL = "http://llm-server:11434/api/chat"

async def analyze_signal(signal_data: dict) -> dict:
    response = await httpx.AsyncClient().post(
        OLLAMA_URL,
        json={
            "model": "qwen3:14b",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": format_signal_prompt(signal_data)}
            ],
            "format": "json",        # Ollama native JSON mode
            "stream": False,
            "options": {
                "temperature": 0.3,   # Детерминированный вывод
                "num_predict": 512,   # Ограничить длину ответа
                "top_p": 0.9
            }
        },
        timeout=30.0
    )
    return parse_llm_response(response.json())
```

### Идея 3.3 — News & Sentiment обогащение

Перед вызовом LLM обогатить сигнал:

```
Источники данных:
├── CryptoPanic API (бесплатный tier: 500 req/day)
│   └── Фильтр: монета + важность "hot"/"important"
├── Fear & Greed Index
│   └── Глобальный рыночный сентимент
├── Twitter/X sentiment (опционально)
│   └── Через API или scraping top influencers
├── Binance Announcements
│   └── Делистинги, апгрейды сети — автоматический REJECT
└── Coinglass (funding, OI, liquidations)
    └── Профессиональный API для деривативов
```

### Идея 3.4 — LLM Caching & Rate Limiting (локальный Ollama)

```
Кэширование (критично — локальный inference медленнее облака):
├── Semantic cache по symbol+direction+timerange
│   └── Если тот же тикер, то же направление, < 30 мин разница
│       → Вернуть кэшированный ответ (не звать Ollama)
├── Redis TTL 30 минут (на Trading Server)
├── Модельная очередь:
│   ├── Max concurrent requests к Ollama: 2 (OLLAMA_NUM_PARALLEL=2)
│   ├── Queue overflow: переключить на qwen3:8b (быстрее)
│   └── Приоритизация: high confidence сигналы → первыми
├── Время ответа бюджет:
│   ├── Qwen3 14B: ~3-5 сек (норма)
│   ├── > 15 сек: fallback на qwen3:8b
│   └── > 30 сек: пропустить raw signal
└── LLM-сервер offline (ночь / выходные):
    ├── llm-filter НЕ блокирует pipeline
    ├── Сигнал проходит с пометкой "⚠️ Без LLM-анализа"
    └── Health check: GET http://llm-server:11434/api/tags (60s interval)
```

### Идея 3.5 — Грейды сигналов в Telegram

Вместо одного типа уведомлений — **грейдированные карточки**:

```
🟢 A-Grade Signal (LLM score 8-10):
   Полная карточка + авто-аппрув (если включен)
   
🟡 B-Grade Signal (LLM score 5-7):
   Стандартная карточка с кнопками Approve/Reject
   
🔴 C-Grade Signal (LLM score 1-4):
   Краткая строчка в дайджесте (не отдельным сообщением)
   Или вообще не отправлять — по настройке
```

---

## Часть IV — ADAPTIVE LEARNING: Обучение на действиях трейдера

### Проблема сейчас
В БД не хватает данных для обучения:
- Нет `rejected_at` (время реакции трейдера)
- Нет `reject_reason` (почему отказался)
- Нет `telegram_user_id` (кто принял решение)
- Нет `manually_closed` (паническое закрытие vs системное)
- Нет `reaction_time_seconds` (как быстро среагировал)
- Нет журнала аудита действий

### Идея 4.1 — Расширение модели данных (TraderAction Log)

Новая таблица `trader_actions`:

```sql
CREATE TABLE trader_actions (
    id SERIAL PRIMARY KEY,
    signal_id INTEGER REFERENCES trade_signals(id),
    trade_id INTEGER REFERENCES executed_trades(id),
    
    -- Кто
    telegram_user_id BIGINT,
    telegram_username VARCHAR(100),
    
    -- Что
    action_type VARCHAR(30) NOT NULL,
    -- Возможные значения:
    -- 'signal_approved', 'signal_rejected',
    -- 'position_closed_manual', 'position_closed_tp', 'position_closed_sl',
    -- 'sl_adjusted', 'tp_adjusted', 'leverage_changed',
    -- 'mode_changed', 'scan_triggered'
    
    -- Контекст решения
    reaction_time_seconds INTEGER,  -- Время от появления сигнала до действия
    reject_reason VARCHAR(100),     -- 'weak_setup', 'wrong_direction', 'too_risky', 
                                    -- 'already_exposed', 'news', 'gut_feeling'
    close_reason VARCHAR(100),      -- 'take_profit', 'stop_loss', 'manual_profit',
                                    -- 'manual_loss', 'cut_risk', 'news'
    comment TEXT,                    -- Свободный комментарий трейдера
    
    -- Снимок состояния на момент действия
    market_snapshot JSONB,          -- Цена, RSI, тренд, funding в момент действия
    pnl_at_action FLOAT,            -- PnL позиции на момент закрытия
    
    created_at TIMESTAMP DEFAULT NOW()
);
```

### Идея 4.2 — Telegram UX для сбора фидбека

При нажатии **Reject** — показывать быстрые причины:

```
❌ Почему отклоняешь?

[📊 Слабый сетап]  [↕️ Плохой R:R]
[🔄 Не то направление]  [📰 Новости]
[💰 Уже в позиции]  [🤷 Интуиция]
[✍️ Другое...]
```

При **ручном закрытии** позиции:

```
🔒 Закрыть позицию #42 ETHUSDT?

[💰 Зафиксировать прибыль]  [🛡️ Сократить риск]
[📰 Из-за новостей]  [😰 Не нравится движение]
```

### Идея 4.3 — Preference Learning Model

На основании накопленных данных (200+ actions) — построить ML-модель предпочтений трейдера:

```
Фичи для модели:
├── Signal features:
│   ├── confidence_score
│   ├── technical_score
│   ├── direction
│   ├── risk_reward_ratio
│   ├── higher_tf_trend
│   ├── market_structure (bos/choch)
│   ├── funding_rate
│   ├── btc_correlation
│   ├── atr_percentile
│   └── volume_ratio
├── Context features:
│   ├── hour_of_day
│   ├── day_of_week
│   ├── open_positions_count
│   ├── daily_pnl_so_far
│   ├── consecutive_losses
│   └── market_regime (trending/ranging/choppy)
└── Historical features:
    ├── win_rate_this_symbol (исторически)
    ├── avg_reaction_time
    └── recent_rejection_rate

Target: approved (1) / rejected (0)

Модель: LightGBM / XGBoost (простой, интерпретируемый)
Обучение: ежедневный ретрейн на всех accumulated actions
Использование: predict_proba() → "трейдер одобрил бы этот сигнал с вероятностью 87%"
```

### Идея 4.4 — Outcome-Based Learning (Обучение на исходах)

Не только учитывать решения трейдера, но и **правильность** этих решений:

```
Матрица обучения:

                    Одобрил           Отклонил
TP hit          ✅ True Positive    ❌ Missed (упущено)
SL hit          ❌ False Positive   ✅ True Negative
Neutral         🟡 Held capital     🟡 Saved time

Метрика оптимизации:
├── Максимизировать: TP hit × approve rate (ловить прибыльные)
├── Минимизировать: SL hit × approve rate (избегать убытков)
└── Бонус: low latency (быстрый approve = раньше в позицию)

Обратная связь в систему:
├── Успешные одобренные → увеличить weight таких паттернов
├── Убыточные одобренные → уменьшить weight, расширить SL
├── Упущенные прибыльные (rejected + TP hit) → снизить порог для таких
└── Правильно отклоненные (rejected + SL hit) → подтвердить rejection pattern
```

### Идея 4.5 — Авто-калибровка порогов

На основе данных автоматически подстраивать параметры:

```
Что калибровать:
├── min_confidence: 60 → adaptive (если win-rate > 60%, снизить до 55)
├── Веса скоринга: по SHAP values из ML-модели
├── R:R multiplier: 2.0 → adaptive (по средней hold duration)
├── ATR multiplier для SL: 1.5 → adaptive (по % SL hits)
└── Фильтры грейдов: A/B/C пороги по historical performance

Частота: еженедельная рекалибрация
Безопасность: изменения в пределах ±20% от текущих значений
Логирование: каждое изменение записывается в audit_log
```

### Идея 4.6 — Локальный Fine-tune LLM на своих данных (LoRA)

Главное преимущество своего LLM-сервера — возможность дообучить модель на собственных торговых данных:

```
Когда запускать: после накопления 500+ trader actions (2-3 месяца)

Что дообучаем:
├── Qwen3 8B (меньшая модель — быстрее файнтюнится)
│   └── LoRA/QLoRA адаптер — не меняем базовые веса
│       ├── VRAM для тренировки: ~10-11 GB (влезет в 12GB)
│       ├── Время: ~2-4 часа на 1000 примеров
│       └── Инструмент: Unsloth (2x быстрее, 60% меньше RAM)
│
├── Датасет для обучения:
│   ├── Input: structured prompt с индикаторами (как в 3.1)
│   ├── Output: JSON с решением трейдера
│   │   ├── approved + tp_hit → "высокое качество, рекомендую"
│   │   ├── approved + sl_hit → "риски недооценены, осторожно"
│   │   ├── rejected (с причиной) → "отклонить: {причина}"
│   │   └── manually_closed → "закрыть раньше: {причина}"
│   └── Фильтрация: только actions с outcome (знаем результат)
│
├── Pipeline:
│   ├── 1. Export данных из PostgreSQL → JSONL
│   ├── 2. Форматирование в chat format (system/user/assistant)
│   ├── 3. QLoRA fine-tune через Unsloth на LLM-сервере
│   ├── 4. Оценка на held-out set (20% данных)
│   ├── 5. Сохранение адаптера: ollama create trading-qwen3 -f Modelfile
│   └── 6. A/B тест: base qwen3:14b vs fine-tuned trading-qwen3:8b
│
└── Результат: модель, которая "думает как ты"
    ├── Знает твои предпочтения по тикерам
    ├── Учитывает твой стиль (агрессивный / консервативный)
    ├── Понимает какие сетапы ты отвергаешь
    └── Со временем улучшается
```

**Периодичность ретрейна:**
```
├── Еженедельно: экспорт новых данных, ретрейн адаптера (~2-4 часа ночью)
├── Ежемесячно: полная оценка качества, сравнение с base model
└── Триггер: если accuracy падает ниже 70% → принудительный ретрейн
```

---

## Часть V — ДОПОЛНИТЕЛЬНЫЕ ИДЕИ

### Идея 5.1 — Smart Position Management (Trailing Stop / Partial TP)

Сейчас позиции управляются только через фиксированный SL и TP. Предложение:

```
Стратегии управления позицией:
├── Trailing Stop:
│   ├── Активируется при достижении 50% пути к TP
│   ├── Trail distance = 1 ATR
│   └── Гарантирует фиксацию прибыли при откате
├── Partial Take Profit:
│   ├── TP1: 50% позиции при R:R 1:1
│   ├── TP2: 30% позиции при R:R 1:2
│   ├── TP3: 20% позиции при R:R 1:3 (или trail)
│   └── SL → Breakeven после TP1
├── Time-based Exit:
│   ├── Если через 2 часа PnL < +0.3% → закрыть (не двигается)
│   └── Конец торговой сессии → закрыть все (или trail tight)
└── Break-even Management:
    └── SL → Entry price после достижения 1R profit
```

### Идея 5.2 — Portfolio Risk Manager

```
Контроль на уровне портфеля:
├── Max concurrent positions: 5 (уже есть в UserSettings)
├── Max exposure per asset: 20% от баланса
├── Max correlated positions: 2 (нельзя 3 лонга в ETH/SOL/AVAX одновременно)
├── Daily loss limit: -3% → auto-switch to QUIET mode
├── Max drawdown: -5% → полная блокировка до ручного сброса
├── Sector diversification: max 2 позиции в одном секторе (L1, DeFi, Meme)
└── Sizing adjustment:
    ├── Win streak (3+): уменьшить размер (не увеличивать!)
    └── Loss streak (3+): уменьшить размер на 50%, повысить min_confidence
```

### Идея 5.3 — Backtest Engine

Эндпоинт `POST /api/v1/stats/backtest` сейчас заглушка. Предложение:

```
Простой backtester:
├── Вход: strategy params + date range
├── Процесс:
│   ├── Загрузить исторические свечи
│   ├── Прогнать алгоритм сканера по каждому бару
│   ├── Записать "виртуальные" сигналы
│   ├── Симулировать execution (entry at next bar, SL/TP)
│   └── Рассчитать equity curve
├── Выход:
│   ├── Total trades, Win rate, Profit Factor
│   ├── Max drawdown, Sharpe ratio
│   ├── Equity curve (для визуализации)
│   └── Per-symbol breakdown
└── Использование:
    ├── Перед изменением параметров → прогнать backtest
    ├── A/B тестирование новых стратегий
    └── Валидация ML-модели на out-of-sample данных
```

### Идея 5.4 — Расширенная утренняя аналитика

```
Morning Briefing v2:
├── Текущее:
│   ├── BTC overnight change
│   ├── Top movers
│   ├── Funding spikes
│   └── Liquidation summary
├── Добавить:
│   ├── 🗺️ Heatmap изменений цен (top-30 монет) — генерировать картинку
│   ├── 📊 Вчерашний performance бота (PnL, win-rate, кол-во сделок)
│   ├── 📰 Key news digest (через CryptoPanic API)
│   ├── 🎯 Сегодняшний план: "На основе ночного анализа:
│   │       - BTC бычий BOS на 4h, ждем откат для лонга
│   │       - SOL высокий фандинг, потенциальный шорт при ослаблении
│   │       - DOGE подозрительные ликвидации, осторожно"
│   ├── 📈 Confidence в сегодняшний день (LLM-based macro analysis)
│   └── ⚙️ Авто-настройки на день:
│       └── "Рынок в ranging mode → повысил min_confidence до 70"
```

### Идея 5.5 — Telegram Dashboard v2

```
Новые команды:
├── /analytics          — Графики прямо в Telegram (matplotlib → png)
│   ├── Equity curve (последние 30 дней)
│   ├── Win-rate по дням недели
│   ├── Best/worst instruments
│   └── Confidence vs actual outcome scatter
├── /journal            — Торговый журнал за сегодня
│   └── Список всех действий с таймстемпами
├── /watchlist add/remove SYMBOL — Персональный watchlist
├── /alert SYMBOL PRICE        — Уведомление при достижении цены
├── /settings                  — Интерактивное меню настроек
│   ├── Риск per trade (inline кнопки: 1% / 2% / 3%)
│   ├── LLM filter (on/off)
│   ├── Signal grade filter (A only / A+B / All)
│   └── Auto-approve threshold
└── /explain {signal_id}       — LLM объяснение: почему сигнал
                                  сгенерирован, какие факторы сработали
```

### Идея 5.6 — Мониторинг и Observability

```
Текущее состояние: логи и всё
Предложение:
├── Prometheus metrics:
│   ├── trading_signals_total{status, symbol, direction}
│   ├── trading_confidence_histogram
│   ├── trading_pnl_total
│   ├── trading_scan_duration_seconds
│   ├── trading_llm_latency_seconds
│   └── trading_rabbitmq_queue_depth
├── Grafana dashboards:
│   ├── Trading Performance
│   ├── Signal Quality
│   ├── System Health
│   └── LLM Filter Stats
└── Alerting:
    ├── RabbitMQ queue backlog > 100 → PagerDuty
    ├── Scan failed 3x → Telegram alert
    ├── Daily PnL < -3% → emergency notification
    └── LLM API errors > 5/hour → switch to bypass mode
```

---

## Часть VI — ПРИОРИТИЗАЦИЯ И ROADMAP

### Приоритет 0 — Критические фиксы (1-2 дня)
> Без этого система работает некорректно

- [ ] Починить WebSocket парсинг combined stream
- [ ] Починить баг временных зон в `calculate_expires_at`
- [ ] Починить TypeError naive vs aware datetime
- [ ] Починить `signal_id=0` в `TradeClosedEvent`
- [ ] Починить невалидные outcome статусы (`positive`/`negative`)
- [ ] Добавить проверку на дубликат с учетом `APPROVED`/`EXECUTED` статусов

### Приоритет 1 — Улучшение алгоритма сканера (3-5 дней)
> Сразу уменьшит количество мусора

- [ ] Переписать `_determine_direction` с учетом всех индикаторов
- [ ] Починить BTC-корреляцию (учитывать направление)
- [ ] Динамический список тикеров (убрать хардкод)
- [ ] Relative liquidation threshold (% от среднего объема)
- [ ] Confluence score (минимум N подтверждений)
- [ ] Asyncio-совместимые HTTP-запросы (убрать блокирование)

### Приоритет 2 — Audit Trail + расширение данных (2-3 дня)
> Фундамент для ML и LLM-обучения

- [ ] Таблица `trader_actions` + миграция
- [ ] `rejected_at`, `reject_reason` в TradeSignal
- [ ] `manually_closed`, `close_reason` в ExecutedTrade
- [ ] Reject-причины в Telegram UI (inline кнопки)
- [ ] Логирование `telegram_user_id` во всех действиях

### Приоритет 3 — LLM Filter сервис + LLM-сервер (4-6 дней)
> Качественный скачок в фильтрации — полностью локально, без API-зависимостей

- [ ] **LLM-сервер:** `ollama pull qwen3:14b`, `qwen3:8b` + warmup скрипт (это должен сделать я - хозяин серверов)
- [ ] **Trading-сервер:** микросервис `llm-filter` (RabbitMQ consumer + Ollama HTTP client)
- [ ] Structured prompt + JSON parsing + retry logic
- [ ] Грейды сигналов A/B/C в Telegram
- [ ] Кэширование ответов в Redis (TTL 30 мин)
- [ ] Fallback: LLM offline → raw passthrough с пометкой ⚠️
- [ ] Health check Ollama + авто-переключение qwen3:14b → qwen3:8b при timeout

### Приоритет 4 — Adaptive Learning (5-7 дней)
> Система становится умнее со временем

- [ ] Preference Learning Model (LightGBM на Trading Server)
- [ ] Outcome-Based Learning pipeline
- [ ] Авто-калибровка порогов (еженедельно)
- [ ] Dashboard метрик модели
- [ ] **Milestone (через 2-3 месяца):** QLoRA fine-tune Qwen3 8B на LLM-сервере

### Приоритет 5 — Продвинутые фичи (ongoing)
> Долгосрочное развитие

- [ ] Smart Position Management (trailing, partial TP)
- [ ] Portfolio Risk Manager
- [ ] Backtest Engine
- [ ] Morning Briefing v2
- [ ] Telegram Dashboard v2
- [ ] Prometheus + Grafana

---

> [!NOTE]
> **Инфраструктура:**
> - **Trading Server** — 24/7, k3s, все микросервисы + PostgreSQL + RabbitMQ + Redis
> - **LLM Server** — AMD 5600, 32GB RAM, 12GB VRAM, Ollama — работает в часы торговой сессии (09:00–18:00 Алматы)
> - Связь между серверами: HTTP (Ollama API на порту 11434)
> - Нулевая зависимость от внешних API — всё локальное
