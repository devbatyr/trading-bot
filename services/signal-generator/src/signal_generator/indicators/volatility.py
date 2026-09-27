"""Volatility regimes and adaptive parameters engine."""

from dataclasses import dataclass
import numpy as np
import pandas as pd
import pandas_ta as ta


@dataclass
class VolatilityMetrics:
    atr: float
    atr_percentile: float  # 0 to 100
    bb_width: float
    bb_width_percentile: float  # 0 to 100
    is_squeeze: bool
    market_regime: str  # "trending", "ranging", "choppy"
    adx: float
    sl_multiplier: float
    min_risk_reward: float


class VolatilityAnalyzer:
    """Calculates volatility metrics and determines market regimes."""

    BASE_SL_MULTIPLIER: float = 1.5

    @classmethod
    def set_base_sl_multiplier(cls, val: float) -> None:
        """Set base SL multiplier (dynamic calibration)."""
        cls.BASE_SL_MULTIPLIER = round(float(val), 2)

    @classmethod
    def analyze(cls, df: pd.DataFrame) -> VolatilityMetrics:
        """Calculate ATR percentiles, BB squeeze, and classify market regime."""
        base_sl = cls.BASE_SL_MULTIPLIER
        if len(df) < 30:
            return VolatilityMetrics(
                atr=0.0,
                atr_percentile=50.0,
                bb_width=0.0,
                bb_width_percentile=50.0,
                is_squeeze=False,
                market_regime="ranging",
                adx=20.0,
                sl_multiplier=base_sl,
                min_risk_reward=2.0,
            )

        high = df["high"]
        low = df["low"]
        close = df["close"]

        # 1. ATR and ATR percentile
        atr_series = ta.atr(high, low, close, length=14)
        if atr_series is None or atr_series.dropna().empty:
            current_atr = float(high.iloc[-1] - low.iloc[-1])
            atr_pct = 50.0
        else:
            current_atr = float(atr_series.iloc[-1])
            valid_atr = atr_series.dropna()
            atr_pct = float((valid_atr < current_atr).mean() * 100)

        # 2. Bollinger Bands width and Squeeze
        bb = ta.bbands(close, length=20, std=2)
        if bb is not None and not bb.empty:
            # Locate upper and lower bands
            bbu_col = [c for c in bb.columns if str(c).startswith("BBU_")][0]
            bbl_col = [c for c in bb.columns if str(c).startswith("BBL_")][0]
            bbm_col = [c for c in bb.columns if str(c).startswith("BBM_")][0]

            bb_width_series = (bb[bbu_col] - bb[bbl_col]) / bb[bbm_col]
            current_bb_width = float(bb_width_series.iloc[-1])
            valid_widths = bb_width_series.dropna()
            bb_width_pct = float((valid_widths < current_bb_width).mean() * 100)
            is_squeeze = bb_width_pct < 20.0
        else:
            current_bb_width = 0.05
            bb_width_pct = 50.0
            is_squeeze = False

        # 3. ADX (Trend strength)
        try:
            adx_df = ta.adx(high, low, close, length=14)
            adx_col = [c for c in adx_df.columns if str(c).startswith("ADX_")][0]
            current_adx = float(adx_df[adx_col].iloc[-1])
        except Exception:
            current_adx = 22.0

        # 4. Market Regime Classification
        # Choppy: ADX < 18 and BB width is stagnant/contracted without clear breakout
        if current_adx < 18.0 and not is_squeeze:
            market_regime = "choppy"
        elif current_adx >= 25.0:
            market_regime = "trending"
        else:
            market_regime = "ranging"

        # 5. Adaptive SL Multiplier & Risk:Reward Requirement
        if atr_pct > 80.0:
            # Extreme volatility: widen stop to avoid noise, demand better R:R
            sl_multiplier = round(base_sl * 1.33, 2)
            min_risk_reward = 2.5
        elif atr_pct < 25.0:
            # Squeeze / low volatility: tight stop, standard R:R
            sl_multiplier = round(base_sl * 0.87, 2)
            min_risk_reward = 2.0
        else:
            sl_multiplier = round(base_sl, 2)
            min_risk_reward = 2.0

        return VolatilityMetrics(
            atr=current_atr,
            atr_percentile=round(atr_pct, 1),
            bb_width=round(current_bb_width, 4),
            bb_width_percentile=round(bb_width_pct, 1),
            is_squeeze=is_squeeze,
            market_regime=market_regime,
            adx=round(current_adx, 1),
            sl_multiplier=sl_multiplier,
            min_risk_reward=min_risk_reward,
        )
