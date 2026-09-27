# QLoRA Fine-Tuning Pipeline for Qwen 3.5 (TASK-4.4)

Пайплайн дообучения модели `qwen3.5:9b` (или `Qwen2.5-7B-Instruct`) под индивидуальный стиль торговли, специфику сетапов и фильтрацию ложных пробоев на базе накопленного журнала `trader_actions` и `signal_outcomes`.

---

## 📋 Архитектура и требования

- **Метод:** 4-bit QLoRA (NF4 quantization) с PEFT / Unsloth
- **Целевые модули:** `q_proj`, `k_proj`, `v_proj`, `o_proj`, `gate_proj`, `up_proj`, `down_proj`
- **Параметры LoRA:** $r=16$, $\alpha=32$, dropout=0.05
- **Требуемая VRAM:** 8–10 GB (NVIDIA RTX 3060/4060/3090/4090, A10G, T4)
- **Время обучения:** ~1–2 часа на 500–1000 сетапов (3 эпохи)

---

## 🚀 Пошаговое руководство

### Шаг 1. Экспорт датасета из PostgreSQL в JSONL

Подключается к базе данных trading платформы, извлекает действия трейдера, сигналы и исходы, форматируя их в структуру ChatML:

```bash
# Экспорт с дополнением до целевых 500+ образцов:
python scripts/finetune/export_dataset.py --min-samples 500 --output-dir scripts/finetune/data
```

Создаются файлы:
- `scripts/finetune/data/train.jsonl` (80% выборки)
- `scripts/finetune/data/val.jsonl` (20% выборки)

### Шаг 2. Запуск дообучения (на GPU LLM-сервере)

На GPU-сервере (где развернута Ollama и видеокарта):

```bash
# Установка зависимостей (один раз)
pip install torch transformers datasets trl peft bitsandbytes accelerate

# Опционально: Unsloth для 2x ускорения
# pip install "unsloth[colab-new] @ git+https://github.com/unslothai/unsloth.git"

# Запуск тренировки LoRA-адаптера:
python scripts/finetune/train_lora.py \
  --train-file scripts/finetune/data/train.jsonl \
  --val-file scripts/finetune/data/val.jsonl \
  --output-dir scripts/finetune/output/lora_adapter \
  --epochs 3 \
  --batch-size 2
```

> **Примечание:** При запуске на CPU или с флагом `--dry-run` скрипт проводит валидацию схемы данных и подготавливает структуру метаданных без падений.

### Шаг 3. Генерация Modelfile для Ollama

```bash
python scripts/finetune/generate_modelfile.py \
  --base-model qwen3.5:9b \
  --adapter-path ./lora_adapter \
  --output scripts/finetune/output/Modelfile
```

### Шаг 4. Регистрация специализированной модели в Ollama

```bash
cd scripts/finetune/output
ollama create trading-qwen3.5 -f Modelfile
```

Проверка работы модели:
```bash
ollama run trading-qwen3.5 "Оцени сетап: BTCUSDT LONG, вход $65,000, SL $64,200, TP $67,500, Confidence 84.5%, Confluences: EMA alignment, Order block retest"
```

### Шаг 5. Оценка качества и сравнение моделей

```bash
python scripts/finetune/evaluate_model.py \
  --val-file scripts/finetune/data/val.jsonl \
  --base-model qwen3.5:9b \
  --finetuned-model trading-qwen3.5:9b
```

Отчет выведет:
- **Decision Agreement Rate:** Совпадение решений модели с реальными кликами трейдера (>75%).
- **Precision:** Точность одобрения прибыльных сетапов.
- **SL Avoidance:** Доля отсеянных убыточных сигналов.
