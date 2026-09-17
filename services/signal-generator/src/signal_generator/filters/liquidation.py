"""Relative liquidation threshold and washout evaluation."""

from typing import Optional
import pandas as pd


class LiquidationAnalyzer:
    """Evaluates liquidation volume relative to asset liquidity."""

    @staticmethod
    def calculate_relative_threshold(df: pd.DataFrame, multiplier: float = 0.25) -> float:
        """Calculate dynamic threshold based on 20-bar average USD volume per 15m candle."""
        if len(df) < 5:
            return 100_000.0

        candle_usd = df["volume"] * df["close"]
        avg_usd = float(candle_usd.tail(20).mean())
        # Threshold is a percentage of average candle turnover
        return max(10_000.0, avg_usd * multiplier)

    @classmethod
    def evaluate_washout(
        cls,
        df: pd.DataFrame,
        direction: str,
        liquidation_data: Optional[dict] = None,
        dry_run: bool = True,
    ) -> tuple[float, str]:
        """Evaluate liquidation cascade.

        Mean-reversion washout bonus:
        - Long setup + heavy Long liquidations = buyers cleared out, oversold bounce (+10)
        - Short setup + heavy Short liquidations = sellers squeezed, overbought reversal (+10)
        """
        threshold = cls.calculate_relative_threshold(df)

        long_liq = 0.0
        short_liq = 0.0

        if liquidation_data:
            long_liq = float(liquidation_data.get("long_liquidation", 0.0) or 0.0)
            short_liq = float(liquidation_data.get("short_liquidation", 0.0) or 0.0)

        # In dry_run or missing liquidation stream: estimate via wick shadow exhaustion
        if (long_liq == 0.0 and short_liq == 0.0) and dry_run and len(df) >= 3:
            c = df.iloc[-1]
            body = abs(c["close"] - c["open"])
            candle_usd = float(c["volume"] * c["close"])

            # Long lower wick = stop loss hunt / long liquidation sweep
            lower_wick = (c["open"] - c["low"]) if c["close"] >= c["open"] else (c["close"] - c["low"])
            if lower_wick > body * 1.8:
                long_liq = candle_usd * 0.35

            # Long upper wick = short squeeze / short liquidation sweep
            upper_wick = (c["high"] - c["close"]) if c["close"] >= c["open"] else (c["high"] - c["open"])
            if upper_wick > body * 1.8:
                short_liq = candle_usd * 0.35

        if direction == "long" and long_liq >= threshold:
            bonus = 10.0
            return bonus, f"Long liquidation washout (${long_liq:,.0f} > ${threshold:,.0f} rel threshold) (+10)"
        elif direction == "short" and short_liq >= threshold:
            bonus = 10.0
            return bonus, f"Short liquidation squeeze (${short_liq:,.0f} > ${threshold:,.0f} rel threshold) (+10)"

        return 0.0, "No liquidation cascade detected"
