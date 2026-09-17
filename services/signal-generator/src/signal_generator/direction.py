"""Multi-factor Direction Detector replacing primitive 2-indicator logic."""

from dataclasses import dataclass
from typing import Optional
import pandas as pd


@dataclass
class DirectionVoteResult:
    direction: Optional[str]  # "long", "short", or None (neutral)
    net_score: float
    confidence_factor: float
    factors: dict[str, float]
    summary: str


class DirectionDetector:
    """Comprehensive direction determination using 6 independent factors."""

    @classmethod
    def determine_direction(
        cls,
        indicators: dict,
        df: pd.DataFrame,
        market_structure: Optional[str] = None,
        higher_tf_trend: Optional[str] = None,
    ) -> DirectionVoteResult:
        """Calculate weighted direction vote.

        Returns 'long', 'short', or None (if votes are ambiguous or contradictory).
        """
        votes: dict[str, float] = {}
        close = float(df["close"].iloc[-1])

        # 1. Trend (EMA Alignment): weight = 1.5
        ema_20 = indicators.get("ema_20", close)
        ema_50 = indicators.get("ema_50", close)
        ema_200 = indicators.get("ema_200", close)

        if close > ema_20 > ema_50:
            votes["ema_trend"] = 1.5
            if close > ema_200:
                votes["ema_trend"] += 0.5  # Full alignment above 200 EMA
        elif close < ema_20 < ema_50:
            votes["ema_trend"] = -1.5
            if close < ema_200:
                votes["ema_trend"] -= 0.5  # Full alignment below 200 EMA
        else:
            votes["ema_trend"] = 0.0

        # 2. Momentum (RSI + MACD): weight = 1.0
        rsi = indicators.get("rsi", 50.0)
        macd = indicators.get("macd", 0.0)
        macd_signal = indicators.get("macd_signal", 0.0)
        macd_hist = indicators.get("macd_hist", 0.0)

        mom_score = 0.0
        if macd > macd_signal and macd_hist >= 0:
            mom_score += 0.6
        elif macd < macd_signal and macd_hist <= 0:
            mom_score -= 0.6

        # RSI logic: healthy trend vs exhaustion
        if 48 <= rsi <= 68:
            mom_score += 0.4  # Healthy bull momentum
        elif 32 <= rsi <= 52:
            mom_score -= 0.4  # Healthy bear momentum
        elif rsi < 30:
            mom_score += 0.7  # Deeply oversold bounce potential
        elif rsi > 70:
            mom_score -= 0.7  # Deeply overbought reversal potential

        votes["momentum"] = round(mom_score, 2)

        # 3. Market Structure (BOS / CHOCH): weight = 1.5
        struct_score = 0.0
        if market_structure:
            if "bullish_bos" in market_structure or "bullish_continuation" in market_structure:
                struct_score = 1.5
            elif "bearish_bos" in market_structure or "bearish_continuation" in market_structure:
                struct_score = -1.5
            elif "bullish_choch" in market_structure:
                struct_score = 1.0  # Trend change early signal
            elif "bearish_choch" in market_structure:
                struct_score = -1.0
        votes["market_structure"] = struct_score

        # 4. Bollinger Bands Positioning: weight = 1.0
        bb_upper = indicators.get("bb_upper", close)
        bb_lower = indicators.get("bb_lower", close)
        bb_middle = indicators.get("bb_middle", close)

        bb_score = 0.0
        if close > bb_middle:
            bb_score += 0.5
            # Bounce from middle or expanding up
            if close >= bb_upper * 0.99:
                bb_score += 0.5
        elif close < bb_middle:
            bb_score -= 0.5
            if close <= bb_lower * 1.01:
                bb_score -= 0.5
        votes["bollinger"] = bb_score

        # 5. Volume Delta: weight = 1.0
        vol_score = 0.0
        if "taker_buy_volume" in df.columns and "volume" in df.columns:
            recent = df.iloc[-3:]
            buy_vol = recent["taker_buy_volume"].sum()
            total_vol = recent["volume"].sum()
            if total_vol > 0:
                buy_ratio = buy_vol / total_vol
                if buy_ratio > 0.55:
                    vol_score = 1.0
                elif buy_ratio < 0.45:
                    vol_score = -1.0
        else:
            # Fallback to price-volume relationship
            last_candle_green = df["close"].iloc[-1] >= df["open"].iloc[-1]
            vol_above_avg = indicators.get("current_volume", 0) > indicators.get("volume_sma", 0)
            if vol_above_avg:
                vol_score = 0.8 if last_candle_green else -0.8
        votes["volume_delta"] = vol_score

        # 6. Higher Timeframe Alignment: weight = 1.5
        htf_score = 0.0
        if higher_tf_trend:
            if "aligned_bullish" in higher_tf_trend:
                htf_score = 1.5
            elif "aligned_bearish" in higher_tf_trend:
                htf_score = -1.5
            elif "bullish" in higher_tf_trend:
                htf_score = 0.8
            elif "bearish" in higher_tf_trend:
                htf_score = -0.8
        votes["higher_tf"] = htf_score

        # Calculate Total Net Score
        net_score = sum(votes.values())

        # Direction threshold: requires clear conviction (>= +2.0 for long, <= -2.0 for short)
        if net_score >= 2.0:
            direction = "long"
            confidence_factor = min(1.0, (net_score - 2.0) / 4.0 + 0.5)
            summary = f"Bullish conviction (+{net_score:.1f}): EMA={votes['ema_trend']}, Mom={votes['momentum']}, HTF={votes['higher_tf']}"
        elif net_score <= -2.0:
            direction = "short"
            confidence_factor = min(1.0, (abs(net_score) - 2.0) / 4.0 + 0.5)
            summary = f"Bearish conviction ({net_score:.1f}): EMA={votes['ema_trend']}, Mom={votes['momentum']}, HTF={votes['higher_tf']}"
        else:
            direction = None  # Neutral / Contradictory -> Discard
            confidence_factor = 0.0
            summary = f"Neutral/Contradictory state ({net_score:.1f}) - setup discarded"

        return DirectionVoteResult(
            direction=direction,
            net_score=round(net_score, 2),
            confidence_factor=round(confidence_factor, 2),
            factors=votes,
            summary=summary,
        )
