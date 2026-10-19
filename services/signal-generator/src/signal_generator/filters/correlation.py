"""Directional BTC correlation adjustment engine."""

from typing import Optional
import numpy as np
import pandas as pd


class DirectionalBTCCorrelation:
    """Calculates correlation with BTC and applies directional bonuses/penalties."""

    @staticmethod
    def calculate_correlation(df_symbol: pd.DataFrame, df_btc: pd.DataFrame) -> float:
        """Calculate Pearson correlation of log returns."""
        if len(df_symbol) < 20 or len(df_btc) < 20:
            return 0.5

        s_returns = np.log(df_symbol["close"] / df_symbol["close"].shift(1)).dropna()
        b_returns = np.log(df_btc["close"] / df_btc["close"].shift(1)).dropna()

        # Align lengths
        min_len = min(len(s_returns), len(b_returns))
        s_tail = s_returns.iloc[-min_len:]
        b_tail = b_returns.iloc[-min_len:]

        corr = float(s_tail.corr(b_tail))
        return 0.0 if np.isnan(corr) else round(corr, 3)

    @classmethod
    def evaluate_adjustment(
        cls,
        symbol: str,
        direction: str,
        correlation: float,
        btc_trend: str,  # "bullish", "bearish", "neutral"
    ) -> tuple[float, str]:
        """Calculate confidence adjustment based on direction and BTC trend.

        Returns (adjustment_points, explanation).
        """
        # BTC never penalizes itself
        if symbol.upper() == "BTCUSDT":
            return 0.0, "BTCUSDT exempt from self-correlation"

        abs_corr = abs(correlation)

        # Low correlation: asset is independent / decoupled
        if abs_corr < 0.3:
            return 0.0, f"Decoupled from BTC (corr={correlation:.2f})"

        # Determine alignment. For a negatively correlated asset the expected
        # move is the opposite of the BTC trend, so BTC bullish favours shorts.
        btc_is_bull = btc_trend == "bullish"
        btc_is_bear = btc_trend == "bearish"
        if correlation < 0:
            expected_up, expected_down = btc_is_bear, btc_is_bull
        else:
            expected_up, expected_down = btc_is_bull, btc_is_bear
        setup_is_long = direction == "long"
        setup_is_short = direction == "short"

        aligned = (setup_is_long and expected_up) or (setup_is_short and expected_down)
        opposed = (setup_is_long and expected_down) or (setup_is_short and expected_up)

        if abs_corr >= 0.7:
            if aligned:
                # Strong tailwind from Bitcoin
                return 8.0, f"High BTC correlation ({correlation:.2f}) aligned with BTC trend (+8)"
            elif opposed:
                # Dangerous headwind against Bitcoin
                return -20.0, f"High BTC correlation ({correlation:.2f}) fighting BTC trend (-20)"
            else:
                return 0.0, f"BTC sideways/neutral with high correlation ({correlation:.2f})"

        elif abs_corr >= 0.4:
            if aligned:
                return 4.0, f"Moderate BTC correlation ({correlation:.2f}) aligned (+4)"
            elif opposed:
                return -10.0, f"Moderate BTC correlation ({correlation:.2f}) opposing BTC trend (-10)"
            else:
                return 0.0, f"Moderate BTC correlation ({correlation:.2f})"

        return 0.0, f"Neutral correlation ({correlation:.2f})"
