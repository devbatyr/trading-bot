#!/usr/bin/env python3
"""Generate Ollama Modelfile for packaging fine-tuned trading Qwen model (TASK-4.4).

Generates a ready-to-use Modelfile that embeds system instructions,
adapter weights, and calibrated inference parameters.
"""

from __future__ import annotations

import argparse
from pathlib import Path

MODELFILE_TEMPLATE = """# Ollama Modelfile for trading-qwen3.5 (Phase 4 Fine-Tuned)
FROM {base_model}

# Attach fine-tuned QLoRA adapter
ADAPTER {adapter_path}

# Trading Inference Hyperparameters
PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER top_k 40
PARAMETER repeat_penalty 1.1
PARAMETER stop "<|im_end|>"
PARAMETER stop "<|endoftext|>"

# System Prompt embodying learned trader preferences
SYSTEM \"\"\"
You are an elite cryptocurrency futures quantitative trader and risk manager.
Analyze the provided technical setup, multi-timeframe trend, market structure,
and liquidity conditions. Deliver an authoritative trading verdict (APPROVE, REJECT, or ADJUST)
with quality grade (A, B, or C), concise rationale in Russian, and risk factors.
Always format output strictly as valid JSON:
{{
  "verdict": "APPROVE | REJECT | ADJUST",
  "grade": "A | B | C",
  "quality_score": 1-10,
  "reasoning": "Краткое обоснование на русском языке",
  "risks": ["Фактор риска 1", "Фактор риска 2"],
  "adjusted_sl": null,
  "adjusted_tp": null
}}
\"\"\"
"""


def generate_modelfile(
    base_model: str = "qwen3.5:9b",
    adapter_path: str = "./lora_adapter",
    output_path: str = "scripts/finetune/output/Modelfile",
) -> str:
    """Generate and write Ollama Modelfile."""
    content = MODELFILE_TEMPLATE.format(
        base_model=base_model,
        adapter_path=adapter_path,
    )
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(content.strip() + "\n", encoding="utf-8")

    print(f"Modelfile generated at: {out_file.resolve()}")
    print("\nTo build and register the model in Ollama on the LLM server:")
    print(f"  ollama create trading-qwen3.5 -f {out_file}")
    print("\nTo test:")
    print("  ollama run trading-qwen3.5 \"Evaluate BTCUSDT Long at $65,000\"")
    return str(out_file)


def main():
    parser = argparse.ArgumentParser(description="Generate Ollama Modelfile for trading model")
    parser.add_argument("--base-model", default="qwen3.5:9b", help="Base model in Ollama")
    parser.add_argument("--adapter-path", default="./lora_adapter", help="Path to LoRA adapter folder")
    parser.add_argument("--output", default="scripts/finetune/output/Modelfile", help="Output Modelfile path")
    args = parser.parse_args()

    generate_modelfile(args.base_model, args.adapter_path, args.output)


if __name__ == "__main__":
    main()
