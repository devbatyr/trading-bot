"""Weighted Scoring Engine and Confluence Validation."""

from dataclasses import dataclass, field
from typing import Optional
import pandas as pd
import pandas_ta as ta


@dataclass
class CategoryScores:
    trend: float = 0.0          # 0.0 to 1.0 (weight 30%)
    momentum: float = 0.0       # 0.0 to 1.0 (weight 25%)
    volatility: float = 0.0     # 0.0 to 1.0 (weight 15%)
    volume: float = 0.0         # 0.0 to 1.0 (weight 15%)
    microstructure: float = 0.0 # 0.0 to 1.0 (weight 15%)

    def to_dict(self) -> dict[str, float]:
        return {
            "trend": round(self.trend, 2),
            "momentum": round(self.momentum, 2),
            "volatility": round(self.volatility, 2),
            "volume": round(self.volume, 2),
            "microstructure": round(self.microstructure, 2),
        }


@dataclass
class ScoringResult:
    total_score: float  # 0.0 to 100.0
    category_scores: CategoryScores
    confluence_count: int
    confluence_passed: bool
    confluences: list[str] = field(default_factory=list)


class WeightedScoringEngine:
    """Calculates normalized multi-factor weighted technical score and confluence."""

    WEIGHT_TREND = 0.30
    WEIGHT_MOMENTUM = 0.25
    WEIGHT_VOLATILITY = 0.15
    WEIGHT_VOLUME = 0.15
    WEIGHT_MICROSTRUCTURE = 0.15

    @classmethod
    def get_weights(cls) -> dict[str, float]:
        """Get current category weights."""
        return {
            "trend": cls.WEIGHT_TREND,
            "momentum": cls.WEIGHT_MOMENTUM,
            "volatility": cls.WEIGHT_VOLATILITY,
            "volume": cls.WEIGHT_VOLUME,
            "microstructure": cls.WEIGHT_MICROSTRUCTURE,
        }

    @classmethod
    def set_weights(
        cls,
        trend: float,
        momentum: float,
        volatility: float,
        volume: float,
        microstructure: float,
    ) -> None:
        """Set normalized category weights (dynamic calibration)."""
        total = trend + momentum + volatility + volume + microstructure
        if total <= 0:
            return
        cls.WEIGHT_TREND = round(trend / total, 4)
        cls.WEIGHT_MOMENTUM = round(momentum / total, 4)
        cls.WEIGHT_VOLATILITY = round(volatility / total, 4)
        cls.WEIGHT_VOLUME = round(volume / total, 4)
        cls.WEIGHT_MICROSTRUCTURE = round(microstructure / total, 4)

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        indicators: dict,
        direction: str,  # "long" or "short"
        higher_tf_trend: Optional[str] = None,
        market_structure: Optional[str] = None,
        funding_rate: Optional[float] = None,
        oi_data: Optional[dict] = None,
        min_confluence: int = 4,
    ) -> ScoringResult:
        """Evaluate weighted factor categories and validate confluence."""
        close = float(df["close"].iloc[-1])
        is_long = direction == "long"

        # ====================================================
        # 1. TREND CATEGORY (Weight 30%)
        # ====================================================
        ema_20 = indicators.get("ema_20", close)
        ema_50 = indicators.get("ema_50", close)
        ema_200 = indicators.get("ema_200", close)

        trend_points = 0.0
        # EMA alignment
        if is_long:
            if close > ema_20 > ema_50:
                trend_points += 0.5
            if close > ema_200:
                trend_points += 0.2
        else:
            if close < ema_20 < ema_50:
                trend_points += 0.5
            if close < ema_200:
                trend_points += 0.2

        # Higher timeframe alignment
        if higher_tf_trend:
            if (is_long and "bullish" in higher_tf_trend) or (not is_long and "bearish" in higher_tf_trend):
                trend_points += 0.3

        trend_score = min(1.0, trend_points)

        # ====================================================
        # 2. MOMENTUM CATEGORY (Weight 25%)
        # ====================================================
        rsi = indicators.get("rsi", 50.0)
        macd = indicators.get("macd", 0.0)
        macd_signal = indicators.get("macd_signal", 0.0)
        macd_hist = indicators.get("macd_hist", 0.0)

        mom_points = 0.0
        # MACD histogram confirmation
        if is_long and macd > macd_signal and macd_hist >= 0:
            mom_points += 0.5
        elif not is_long and macd < macd_signal and macd_hist <= 0:
            mom_points += 0.5

        # RSI sweet-spot or oversold/overbought bounce
        if is_long:
            if 45 <= rsi <= 68:
                mom_points += 0.3  # Sustained bullish momentum
            elif rsi < 35:
                mom_points += 0.5  # Mean reversion bounce
        else:
            if 32 <= rsi <= 55:
                mom_points += 0.3  # Sustained bearish momentum
            elif rsi > 65:
                mom_points += 0.5  # Mean reversion rejection

        # Stochastic RSI / Fast momentum
        try:
            stoch = ta.stochrsi(df["close"], length=14)
            if stoch is not None and not stoch.empty:
                k_col = [c for c in stoch.columns if "k" in str(c).lower()][0]
                d_col = [c for c in stoch.columns if "d" in str(c).lower()][0]
                k = float(stoch[k_col].iloc[-1])
                d = float(stoch[d_col].iloc[-1])
                if is_long and k > d and k < 80:
                    mom_points += 0.2
                elif not is_long and k < d and k > 20:
                    mom_points += 0.2
        except Exception:
            pass

        momentum_score = min(1.0, mom_points)

        # ====================================================
        # 3. VOLATILITY CATEGORY (Weight 15%)
        # ====================================================
        bb_upper = indicators.get("bb_upper", close)
        bb_lower = indicators.get("bb_lower", close)
        bb_middle = indicators.get("bb_middle", close)

        vol_points = 0.0
        if is_long:
            # Good location: bouncing off lower/middle or riding upper
            if close >= bb_middle:
                vol_points += 0.5
            if close <= bb_lower * 1.01:
                vol_points += 0.5  # Rebound from lower band
        else:
            if close <= bb_middle:
                vol_points += 0.5
            if close >= bb_upper * 0.99:
                vol_points += 0.5  # Rejection from upper band

        volatility_score = min(1.0, max(0.2, vol_points))

        # ====================================================
        # 4. VOLUME CATEGORY (Weight 15%)
        # ====================================================
        curr_vol = indicators.get("current_volume", 0)
        vol_sma = indicators.get("volume_sma", 1)
        vol_ratio = (curr_vol / vol_sma) if vol_sma > 0 else 1.0

        volume_points = 0.0
        if vol_ratio >= 1.5:
            volume_points += 0.6
        elif vol_ratio >= 1.1:
            volume_points += 0.4
        else:
            volume_points += 0.2

        if "taker_buy_volume" in df.columns and "volume" in df.columns:
            recent_buy = df["taker_buy_volume"].iloc[-3:].sum()
            recent_tot = df["volume"].iloc[-3:].sum()
            if recent_tot > 0:
                ratio = recent_buy / recent_tot
                if (is_long and ratio > 0.52) or (not is_long and ratio < 0.48):
                    volume_points += 0.4

        volume_score = min(1.0, volume_points)

        # ====================================================
        # 5. MICROSTRUCTURE CATEGORY (Weight 15%)
        # ====================================================
        micro_points = 0.0
        if market_structure:
            if (is_long and "bullish" in market_structure) or (not is_long and "bearish" in market_structure):
                micro_points += 0.5

        if funding_rate is not None:
            # Paid to hold position
            if (is_long and funding_rate < 0.0) or (not is_long and funding_rate > 0.0002):
                micro_points += 0.3
            elif (is_long and funding_rate < 0.0003) or (not is_long and funding_rate > -0.0003):
                micro_points += 0.2

        if oi_data and float(oi_data.get("open_interest", 0.0)) > 0:
            micro_points += 0.2

        microstructure_score = min(1.0, max(0.2, micro_points))

        # ====================================================
        # TOTAL WEIGHTED SCORE CALCULATION
        # ====================================================
        cat_scores = CategoryScores(
            trend=trend_score,
            momentum=momentum_score,
            volatility=volatility_score,
            volume=volume_score,
            microstructure=microstructure_score,
        )

        weighted_sum = (
            trend_score * cls.WEIGHT_TREND
            + momentum_score * cls.WEIGHT_MOMENTUM
            + volatility_score * cls.WEIGHT_VOLATILITY
            + volume_score * cls.WEIGHT_VOLUME
            + microstructure_score * cls.WEIGHT_MICROSTRUCTURE
        )
        total_score = round(weighted_sum * 100.0, 1)

        # ====================================================
        # CONFLUENCE SCORE (Independent Confirmations Count)
        # ====================================================
        confluences = []

        # 1. EMA alignment
        if trend_score >= 0.5:
            confluences.append("EMA Alignment Confirmed")

        # 2. RSI momentum
        if (is_long and 45 <= rsi <= 72) or (not is_long and 28 <= rsi <= 55):
            confluences.append("RSI Momentum In Favor")

        # 3. MACD histogram
        if (is_long and macd > macd_signal) or (not is_long and macd < macd_signal):
            confluences.append("MACD Direction Aligned")

        # 4. Volume expansion
        if vol_ratio >= 1.15:
            confluences.append(f"Volume Expansion ({vol_ratio:.1f}x SMA20)")

        # 5. Higher TF trend
        if higher_tf_trend and ((is_long and "bullish" in higher_tf_trend) or (not is_long and "bearish" in higher_tf_trend)):
            confluences.append("Higher TF Trend Aligned (1h/4h)")

        # 6. Market structure
        if market_structure and ((is_long and "bullish" in market_structure) or (not is_long and "bearish" in market_structure)):
            confluences.append(f"Market Structure ({market_structure})")

        # 7. Funding rate favorable
        if funding_rate is not None:
            if (is_long and funding_rate <= 0.0002) or (not is_long and funding_rate >= -0.0002):
                confluences.append("Funding Rate Favorable")

        confluence_count = len(confluences)
        confluence_passed = confluence_count >= min_confluence

        return ScoringResult(
            total_score=total_score,
            category_scores=cat_scores,
            confluence_count=confluence_count,
            confluence_passed=confluence_passed,
            confluences=confluences,
        )
