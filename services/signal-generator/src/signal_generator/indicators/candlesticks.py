"""Candlestick pattern detection for reversal and continuation setups."""

from dataclasses import dataclass
from typing import Optional
import pandas as pd


@dataclass
class PatternResult:
    name: str
    direction: str  # "bullish" or "bearish"
    confidence_bonus: float  # +5 to +10
    description: str


class CandlestickPatternDetector:
    """Detects key high-probability candlestick patterns."""

    @staticmethod
    def detect_patterns(
        df: pd.DataFrame,
        near_key_level: bool = False,
    ) -> list[PatternResult]:
        """Detect candlestick patterns on latest candles.

        Bonus is augmented if pattern forms near support/resistance or Order Block.
        """
        if len(df) < 5:
            return []

        patterns: list[PatternResult] = []
        c0 = df.iloc[-1]  # Current candle
        c1 = df.iloc[-2]  # Previous candle
        c2 = df.iloc[-3]  # Two candles ago

        body0 = abs(c0["close"] - c0["open"])
        range0 = c0["high"] - c0["low"]
        is_green0 = c0["close"] >= c0["open"]
        is_red0 = c0["close"] < c0["open"]

        body1 = abs(c1["close"] - c1["open"])
        range1 = c1["high"] - c1["low"]
        is_green1 = c1["close"] >= c1["open"]
        is_red1 = c1["close"] < c1["open"]

        level_multiplier = 1.3 if near_key_level else 1.0

        # 1. Pin Bar / Hammer (lower wick >= 2 * body, small upper shadow)
        if range0 > 0:
            lower_wick0 = (c0["open"] - c0["low"]) if is_green0 else (c0["close"] - c0["low"])
            upper_wick0 = (c0["high"] - c0["close"]) if is_green0 else (c0["high"] - c0["open"])

            if lower_wick0 >= 2.0 * max(body0, range0 * 0.1) and upper_wick0 <= range0 * 0.25:
                patterns.append(
                    PatternResult(
                        name="Hammer / Bullish Pin Bar",
                        direction="bullish",
                        confidence_bonus=round(8.0 * level_multiplier, 1),
                        description="Long lower shadow indicates aggressive buyers rejection",
                    )
                )

            # Shooting Star / Bearish Pin Bar (upper wick >= 2 * body)
            if upper_wick0 >= 2.0 * max(body0, range0 * 0.1) and lower_wick0 <= range0 * 0.25:
                patterns.append(
                    PatternResult(
                        name="Shooting Star / Bearish Pin Bar",
                        direction="bearish",
                        confidence_bonus=round(8.0 * level_multiplier, 1),
                        description="Long upper shadow indicates aggressive sellers rejection",
                    )
                )

        # 2. Bullish / Bearish Engulfing
        if is_red1 and is_green0 and c0["close"] > c1["open"] and c0["open"] < c1["close"]:
            patterns.append(
                PatternResult(
                    name="Bullish Engulfing",
                    direction="bullish",
                    confidence_bonus=round(7.0 * level_multiplier, 1),
                    description="Bullish candle completely engulfs prior bearish body",
                )
            )
        elif is_green1 and is_red0 and c0["close"] < c1["open"] and c0["open"] > c1["close"]:
            patterns.append(
                PatternResult(
                    name="Bearish Engulfing",
                    direction="bearish",
                    confidence_bonus=round(7.0 * level_multiplier, 1),
                    description="Bearish candle completely engulfs prior bullish body",
                )
            )

        # 3. Morning Star (red, small body gap/base, strong green)
        is_red2 = c2["close"] < c2["open"]
        is_green2 = c2["close"] >= c2["open"]

        if is_red2 and (body1 <= body0 * 0.5) and is_green0 and c0["close"] > (c2["open"] + c2["close"]) / 2:
            patterns.append(
                PatternResult(
                    name="Morning Star",
                    direction="bullish",
                    confidence_bonus=round(9.0 * level_multiplier, 1),
                    description="Three-bar reversal: bearish impulse, base consolidation, strong bullish confirmation",
                )
            )
        elif is_green2 and (body1 <= body0 * 0.5) and is_red0 and c0["close"] < (c2["open"] + c2["close"]) / 2:
            patterns.append(
                PatternResult(
                    name="Evening Star",
                    direction="bearish",
                    confidence_bonus=round(9.0 * level_multiplier, 1),
                    description="Three-bar reversal: bullish impulse, base consolidation, strong bearish breakdown",
                )
            )

        # 4. Three White Soldiers / Three Black Crows
        if len(df) >= 4:
            c3 = df.iloc[-4]
            if is_green0 and is_green1 and (c2["close"] >= c2["open"]):
                if c0["close"] > c1["close"] > c2["close"]:
                    patterns.append(
                        PatternResult(
                            name="Three White Soldiers",
                            direction="bullish",
                            confidence_bonus=round(6.0 * level_multiplier, 1),
                            description="Three consecutive advancing bullish bars indicating sustained pressure",
                        )
                    )
            elif is_red0 and is_red1 and (c2["close"] < c2["open"]):
                if c0["close"] < c1["close"] < c2["close"]:
                    patterns.append(
                        PatternResult(
                            name="Three Black Crows",
                            direction="bearish",
                            confidence_bonus=round(6.0 * level_multiplier, 1),
                            description="Three consecutive declining bearish bars indicating sustained selling",
                        )
                    )

        return patterns
