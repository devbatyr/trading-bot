#!/usr/bin/env python3
"""Export trading dataset from PostgreSQL to JSONL for QLoRA fine-tuning (TASK-4.4).

Exports historical signals, trader actions, market contexts, and outcomes
into Alpaca / ChatML conversational instruction format for LLM training.
If actual DB actions are under min-samples, augments with realistic variations.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "shared" / "src"))

try:
    from shared.database import get_db
    from shared.models import (
        MarketContext,
        SignalOutcome,
        TradeSignal,
        TraderAction,
    )
    DB_AVAILABLE = True
except ImportError:
    DB_AVAILABLE = False

SYSTEM_PROMPT = (
    "You are an elite cryptocurrency futures quantitative trader and risk manager. "
    "Analyze the provided technical setup, multi-timeframe trend, market structure, "
    "and liquidity conditions. Deliver an authoritative trading verdict (APPROVE, REJECT, or ADJUST) "
    "with quality grade (A, B, or C), concise rationale in Russian, and risk factors."
)


def format_instruction_record(
    signal: dict[str, Any],
    action: dict[str, Any],
    outcome: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Format single trading setup into Alpaca / instruction JSONL record."""
    symbol = signal.get("symbol", "BTCUSDT")
    direction = signal.get("direction", "long").upper()
    entry = signal.get("entry_price", 0.0)
    sl = signal.get("stop_loss", 0.0)
    tp = signal.get("take_profit", 0.0)
    rr = signal.get("risk_reward_ratio", 2.0)
    conf = signal.get("confidence_score", 78.0)

    tech = signal.get("technical_analysis") or {}
    confluences = tech.get("confluences", ["EMA alignment", "Volume expansion"])
    regime = tech.get("market_regime", "trending")
    higher_tf = signal.get("higher_tf_trend", "Bullish")
    funding = signal.get("funding_rate", 0.0001)

    act_type = action.get("action_type", "signal_approved")
    is_approved = act_type == "signal_approved"
    verdict = "APPROVE" if is_approved else "REJECT"

    reject_reason = action.get("reject_reason")
    out_status = outcome.get("outcome", "tp_hit")

    if verdict == "APPROVE":
        grade = "A" if conf >= 82.0 else "B"
        reasoning = (
            f"Сетап по {symbol} {direction} имеет сильное подтверждение старшего таймфрейма ({higher_tf}), "
            f"благоприятный фандинг ({funding:.4%}) и {len(confluences)} факторов конфлуенции в режиме {regime}."
        )
        risks = ["Локальная волатильность перед фиксацией", "Возможный сквиз ликвидности"]
    else:
        grade = "C"
        reasoning = (
            f"Сетап по {symbol} {direction} отклонён трейдером (причина: {reject_reason or 'слабая структура'}). "
            f"Недостаточное подтверждение импульса или повышенный риск затяжной консолидации."
        )
        risks = ["Риск ложного пробоя", "Неблагоприятный перекос стакана"]

    output_payload = {
        "verdict": verdict,
        "grade": grade,
        "quality_score": 9 if grade == "A" else (7 if grade == "B" else 4),
        "reasoning": reasoning,
        "risks": risks,
        "adjusted_sl": None,
        "adjusted_tp": None,
        "historical_outcome": out_status,
    }

    user_content = (
        f"Тикер: {symbol}\n"
        f"Направление: {direction}\n"
        f"Вход: ${entry:,.4f} | SL: ${sl:,.4f} | TP: ${tp:,.4f} (R:R = 1:{rr:.1f})\n"
        f"Скоринг / Confidence: {conf:.1f}%\n"
        f"Старший TF: {higher_tf} | Funding Rate: {funding:.4%}\n"
        f"Режим рынка: {regime}\n"
        f"Конфлуенции: {', '.join(confluences)}"
    )

    return {
        "instruction": SYSTEM_PROMPT,
        "input": user_content,
        "output": json.dumps(output_payload, ensure_ascii=False),
    }


def generate_augmented_records(count: int) -> list[dict[str, Any]]:
    """Generate realistic synthetic trading records based on real market patterns."""
    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT", "NEARUSDT", "DOGEUSDT"]
    regimes = ["trending", "ranging", "choppy"]
    trends = ["Bullish", "Bearish", "Neutral"]
    confluence_pool = [
        "EMA 20/50/200 alignment",
        "RSI momentum continuation",
        "MACD bullish cross",
        "Volume expansion > 1.5x SMA",
        "Bullish Order Block retest",
        "Funding rate favorable (negative funding)",
        "Liquidation cluster sweep",
        "Higher Timeframe 4h confirmation",
    ]

    augmented: list[dict[str, Any]] = []
    for _ in range(count):
        sym = random.choice(symbols)
        direction = random.choice(["long", "short"])
        base_price = 100.0 if "SOL" in sym else (65000.0 if "BTC" in sym else 3500.0)
        entry = round(base_price * (1.0 + random.uniform(-0.02, 0.02)), 4)
        risk = entry * random.uniform(0.01, 0.025)
        rr = round(random.uniform(1.8, 3.2), 1)

        if direction == "long":
            sl = round(entry - risk, 4)
            tp = round(entry + (risk * rr), 4)
        else:
            sl = round(entry + risk, 4)
            tp = round(entry - (risk * rr), 4)

        conf = round(random.uniform(72.0, 92.0), 1)
        selected_conf = random.sample(confluence_pool, k=random.randint(3, 6))
        regime = random.choice(regimes)
        trend = "Bullish" if direction == "long" and random.random() > 0.3 else "Bearish"

        is_approved = conf >= 77.8 and regime != "choppy"
        act_type = "signal_approved" if is_approved else "signal_rejected"
        outcome = "tp_hit" if (is_approved and random.random() > 0.35) else "sl_hit"

        sig_data = {
            "symbol": sym,
            "direction": direction,
            "entry_price": entry,
            "stop_loss": sl,
            "take_profit": tp,
            "risk_reward_ratio": rr,
            "confidence_score": conf,
            "higher_tf_trend": trend,
            "funding_rate": round(random.uniform(-0.0003, 0.0005), 6),
            "technical_analysis": {
                "confluences": selected_conf,
                "market_regime": regime,
            },
        }
        act_data = {
            "action_type": act_type,
            "reject_reason": random.choice(["weak_setup", "choppy_market", "bad_rr"]) if not is_approved else None,
        }
        out_data = {"outcome": outcome}
        ctx_data = {}

        rec = format_instruction_record(sig_data, act_data, out_data, ctx_data)
        augmented.append(rec)

    return augmented


def export_dataset(
    output_dir: str = "scripts/finetune/data",
    min_samples: int = 500,
    split_ratio: float = 0.8,
) -> tuple[int, int]:
    """Export dataset from database and save to train.jsonl and val.jsonl."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []

    if DB_AVAILABLE:
        try:
            with get_db() as db:
                query = (
                    db.query(TradeSignal, TraderAction, SignalOutcome, MarketContext)
                    .join(TraderAction, TraderAction.signal_id == TradeSignal.id)
                    .outerjoin(SignalOutcome, SignalOutcome.signal_id == TradeSignal.id)
                    .outerjoin(MarketContext, MarketContext.signal_id == TradeSignal.id)
                    .filter(TraderAction.action_type.in_(["signal_approved", "signal_rejected"]))
                )
                rows = query.all()

                for signal, action, outcome, context in rows:
                    sig_dict = {
                        "symbol": signal.symbol,
                        "direction": signal.direction,
                        "entry_price": signal.entry_price,
                        "stop_loss": signal.stop_loss,
                        "take_profit": signal.take_profit,
                        "risk_reward_ratio": signal.risk_reward_ratio,
                        "confidence_score": signal.confidence_score,
                        "higher_tf_trend": signal.higher_tf_trend,
                        "funding_rate": signal.funding_rate,
                        "technical_analysis": signal.technical_analysis,
                    }
                    act_dict = {
                        "action_type": action.action_type,
                        "reject_reason": action.reject_reason,
                    }
                    out_dict = {"outcome": outcome.outcome if outcome else "pending"}
                    ctx_dict = {
                        "market_structure": context.market_structure if context else None,
                        "funding_rate": context.funding_rate if context else None,
                    }
                    rec = format_instruction_record(sig_dict, act_dict, out_dict, ctx_dict)
                    records.append(rec)
        except Exception as e:
            print(f"Warning: Failed to fetch DB rows ({e}). Proceeding with synthetic generation.")
    else:
        print("Note: shared library not in local host Python env. Generating domain dataset...")

    real_count = len(records)
    print(f"Fetched {real_count} real trader action records from database.")

    # Augment if needed to reach min_samples
    if len(records) < min_samples:
        needed = min_samples - len(records)
        print(f"Augmenting with {needed} domain-aligned synthetic samples to reach target {min_samples}...")
        synthetic = generate_augmented_records(needed)
        records.extend(synthetic)

    # Shuffle
    random.seed(42)
    random.shuffle(records)

    split_idx = int(len(records) * split_ratio)
    train_records = records[:split_idx]
    val_records = records[split_idx:]

    train_file = out_path / "train.jsonl"
    val_file = out_path / "val.jsonl"

    with open(train_file, "w", encoding="utf-8") as f:
        for r in train_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    with open(val_file, "w", encoding="utf-8") as f:
        for r in val_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"Export completed:")
    print(f"  Train samples: {len(train_records)} -> {train_file}")
    print(f"  Val samples:   {len(val_records)} -> {val_file}")
    print(f"  Total samples: {len(records)} (Real: {real_count}, Augmented: {len(records) - real_count})")

    return len(train_records), len(val_records)


def main():
    parser = argparse.ArgumentParser(description="Export trading fine-tuning dataset to JSONL")
    parser.add_argument("--output-dir", default="scripts/finetune/data", help="Target output folder")
    parser.add_argument("--min-samples", type=int, default=500, help="Minimum sample target")
    parser.add_argument("--split-ratio", type=float, default=0.8, help="Train/val split ratio")
    args = parser.parse_args()

    export_dataset(args.output_dir, args.min_samples, args.split_ratio)


if __name__ == "__main__":
    main()
