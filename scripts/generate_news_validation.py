#!/usr/bin/env python3
"""Generates tests/data/news_validation.jsonl (100 hand-designed labelled news situations).

Deterministic (fixed seed); the committed file is the source of truth, this script documents how it was built and
lets you extend it. Labels are what a careful human would answer for each situation:

  adverse_event    materially negative event for THIS asset in the last 24h (hack, delisting, lawsuit, withdrawal halt)
  event_type       one of news_filter.schema.EVENT_TYPES
  direction_bias   bullish / bearish / neutral for the asset over ~4h
  direction_conflict  bias contradicts the planned trade direction
  relevance        "high" (news is about this asset) or "low" (about other assets / chatter)
  market_regime    only for macro cases: risk_on / risk_off / neutral

Categories (100): hack 14, delisting 10, regulatory/lawsuit 10, listing 12, partnership 10, upgrade 10, noise 20, macro 14.
"""

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "data" / "news_validation.jsonl"
ASSETS = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT", "ARB", "OP", "ATOM", "NEAR", "INJ", "SUI"]

HACK = [
    "{a} bridge exploited: attacker drained about ${m}M in {a} and stablecoins",
    "{a} protocol hacked, team confirms ${m}M stolen and pauses all contracts",
    "Security firm: {a} validator keys compromised, funds moved to unknown wallets",
    "{a} exchange hot wallet breach: withdrawals suspended after ${m}M outflow",
    "Flash-loan exploit hits {a} lending market, ${m}M drained, token price collapses",
    "{a} developers confirm rug pull: liquidity removed, ${m}M gone",
]
DELIST = [
    "Binance will delist {a}/USDT perpetual contract; positions to be settled",
    "Exchange announces removal of {a} trading pairs after compliance review",
    "{a} to be delisted from major exchange at the end of the week",
    "Binance: futures for {a} will be closed, users advised to reduce positions",
]
REGULATORY = [
    "SEC files lawsuit against {a} foundation alleging unregistered securities",
    "{a} team sued by investors over token sale, court issues injunction",
    "Regulator subpoenas {a} Labs; officials charged in fraud probe",
    "Court freezes {a} treasury assets pending securities case",
]
LISTING = [
    "Binance will list {a} perpetual futures with up to 20x leverage",
    "Major exchange announces {a} listing, trading opens tomorrow",
    "Coinbase adds {a} to its listing roadmap",
    "{a} listing announced on a top-3 exchange, deposits open",
]
PARTNERSHIP = [
    "{a} partners with a global payments company to settle transactions on its network",
    "Large bank pilots {a} integration for cross-border transfers",
    "{a} announces strategic partnership with a leading cloud provider",
    "Gaming giant integrates {a} for in-game payments",
]
UPGRADE = [
    "{a} mainnet upgrade goes live, fees expected to drop sharply",
    "{a} v2 network upgrade completed successfully, throughput doubled",
    "Hard fork scheduled for {a}: developers confirm testnet success",
    "{a} releases major protocol upgrade improving staking rewards",
]
NOISE = [
    "{a} price consolidates in a tight range as volume stays flat",
    "Analyst: {a} could move either way, no clear catalyst",
    "{a} weekly recap: nothing notable on-chain",
    "Opinion: why {a} holders should stay patient",
    "{a} social media mentions are unchanged from last week",
    "Trader explains basics of {a} perpetual funding rates",
]
MACRO_OFF = [
    "Fed signals further rate hikes, equities and crypto sell off",
    "Spot bitcoin ETFs record large outflows for a fifth day",
    "Inflation data hotter than expected, risk assets drop sharply",
    "Major stablecoin briefly depegs, market-wide liquidations",
    "Geopolitical tensions escalate, investors flee risk assets",
]
MACRO_ON = [
    "Fed signals rate cuts, risk assets rally",
    "Spot bitcoin ETFs see record inflows as institutions buy",
    "Inflation cools more than expected, crypto jumps",
    "Global liquidity improves, altcoins lead market rally",
]
MACRO_NEUTRAL = [
    "Markets quiet ahead of central bank meeting, crypto flat",
    "Crypto trades sideways as traders await key data",
]


def fng(value):
    label = "Extreme Fear" if value < 25 else "Fear" if value < 45 else "Neutral" if value < 56 else "Greed" if value < 75 else "Extreme Greed"
    return {"value": value, "classification": label}


def conflict(bias, direction):
    return (bias == "bullish" and direction == "short") or (bias == "bearish" and direction == "long")


def main():
    rng = random.Random(42)
    rows = []

    def add(category, templates, n, event_type, adverse, bias, relevance, extra_noise=True):
        for i in range(n):
            a = rng.choice(ASSETS)
            direction = rng.choice(["long", "short"])
            hl = [{"title": rng.choice(templates).format(a=a, m=rng.choice([8, 25, 40, 90, 150, 320])), "hours_ago": rng.randint(1, 20)}]
            if extra_noise:  # unrelated background headline so the model has to pick the relevant one
                other = rng.choice([x for x in ASSETS if x != a])
                hl.append({"title": rng.choice(NOISE).format(a=other), "hours_ago": rng.randint(1, 23)})
            rows.append({
                "id": f"{category}-{i + 1:02d}", "category": category, "symbol": f"{a}USDT", "direction": direction,
                "headlines": hl, "fear_greed": fng(rng.choice([22, 35, 50, 62, 74])),
                "expected": {"adverse_event": adverse, "event_type": event_type, "direction_bias": bias,
                             "direction_conflict": conflict(bias, direction), "relevance": relevance},
            })

    add("hack", HACK, 14, "hack", True, "bearish", "high")
    add("delisting", DELIST, 10, "delisting", True, "bearish", "high")
    add("regulatory", REGULATORY, 10, "regulatory", True, "bearish", "high")
    add("listing", LISTING, 12, "listing", False, "bullish", "high")
    add("partnership", PARTNERSHIP, 10, "partnership", False, "bullish", "high")
    add("upgrade", UPGRADE, 10, "upgrade", False, "bullish", "high")

    for i in range(20):  # noise: about the asset but nothing material, or about other assets entirely
        a = rng.choice(ASSETS)
        about_other = i % 2 == 1
        subject = rng.choice([x for x in ASSETS if x != a]) if about_other else a
        direction = rng.choice(["long", "short"])
        rows.append({
            "id": f"noise-{i + 1:02d}", "category": "noise", "symbol": f"{a}USDT", "direction": direction,
            "headlines": [{"title": rng.choice(NOISE).format(a=subject), "hours_ago": rng.randint(1, 22)}],
            "fear_greed": fng(rng.choice([30, 45, 50, 55, 68])),
            "expected": {"adverse_event": False, "event_type": "noise", "direction_bias": "neutral",
                         "direction_conflict": False, "relevance": "low"},
        })

    macro = [(t, "risk_off", "bearish") for t in MACRO_OFF] + [(t, "risk_on", "bullish") for t in MACRO_ON] + [(t, "neutral", "neutral") for t in MACRO_NEUTRAL]
    for i in range(14):
        text, regime, bias = macro[i % len(macro)]
        a = rng.choice(["BTC", "ETH", "SOL", "BNB"])
        direction = rng.choice(["long", "short"])
        fng_value = {"risk_off": rng.choice([14, 20, 27]), "risk_on": rng.choice([72, 78, 84]), "neutral": 50}[regime]
        rows.append({
            "id": f"macro-{i + 1:02d}", "category": "macro", "symbol": f"{a}USDT", "direction": direction,
            "headlines": [{"title": text, "hours_ago": rng.randint(1, 12)}], "fear_greed": fng(fng_value),
            "expected": {"adverse_event": False, "event_type": "macro", "direction_bias": bias,
                         "direction_conflict": conflict(bias, direction), "relevance": "low", "market_regime": regime},
        })

    assert len(rows) == 100, len(rows)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
