"""Market structure analysis: MTF BOS/CHOCH detection and Order Block zones."""

from dataclasses import dataclass
from typing import Optional
import numpy as np
import pandas as pd
import pandas_ta as ta
from scipy.signal import argrelextrema


@dataclass
class OrderBlock:
    type: str  # "bullish" (demand) or "bearish" (supply)
    low: float
    high: float
    candle_idx: int
    is_retested: bool = False


@dataclass
class StructureAnalysis:
    structure: str  # "bullish_bos", "bearish_bos", "bullish_choch", "bearish_choch", "ranging"
    bos: bool
    choch: bool
    order_block: Optional[OrderBlock] = None
    last_swing_high: Optional[float] = None
    last_swing_low: Optional[float] = None
    trend_state: str = "neutral"  # "uptrend", "downtrend", "ranging"


class MarketStructureAnalyzer:
    """Analyzes market structure and Smart Money Concept (SMC) order blocks."""

    @staticmethod
    def detect_swings(df: pd.DataFrame, order: int = 5, min_atr_mult: float = 0.5) -> tuple[pd.Series, pd.Series]:
        """Detect swing highs and lows filtered by ATR amplitude to eliminate noise."""
        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values

        # Calculate ATR for minimum swing amplitude
        atr_series = ta.atr(df["high"], df["low"], df["close"], length=14)
        atr_val = float(atr_series.iloc[-1]) if atr_series is not None and not atr_series.empty else (highs[-1] - lows[-1])
        min_amplitude = atr_val * min_atr_mult

        # Local extrema
        high_idx = argrelextrema(highs, np.greater, order=order)[0]
        low_idx = argrelextrema(lows, np.less, order=order)[0]

        # Filter swing points with sufficient amplitude
        filtered_high_idx = []
        for idx in high_idx:
            # Check difference with preceding low
            preceding_lows = [l for l in lows[max(0, idx - order * 2):idx]]
            if preceding_lows and (highs[idx] - min(preceding_lows)) >= min_amplitude:
                filtered_high_idx.append(idx)

        filtered_low_idx = []
        for idx in low_idx:
            preceding_highs = [h for h in highs[max(0, idx - order * 2):idx]]
            if preceding_highs and (max(preceding_highs) - lows[idx]) >= min_amplitude:
                filtered_low_idx.append(idx)

        is_high = pd.Series(False, index=df.index)
        is_low = pd.Series(False, index=df.index)

        if filtered_high_idx:
            is_high.iloc[filtered_high_idx] = True
        if filtered_low_idx:
            is_low.iloc[filtered_low_idx] = True

        return is_high, is_low

    @classmethod
    def analyze_structure(
        cls,
        df_15m: pd.DataFrame,
        df_1h: Optional[pd.DataFrame] = None,
    ) -> StructureAnalysis:
        """Analyze market structure on 1h (primary) and 15m (entry timing)."""
        # Primary structure on 1h if available, otherwise on 15m with larger swing window
        ref_df = df_1h if df_1h is not None and len(df_1h) >= 30 else df_15m
        is_high, is_low = cls.detect_swings(ref_df, order=4, min_atr_mult=0.5)

        swing_highs = ref_df[is_high]["high"]
        swing_lows = ref_df[is_low]["low"]

        if len(swing_highs) < 2 or len(swing_lows) < 2:
            return StructureAnalysis(
                structure="ranging",
                bos=False,
                choch=False,
                trend_state="ranging",
            )

        sh1, sh2 = swing_highs.iloc[-2], swing_highs.iloc[-1]
        sl1, sl2 = swing_lows.iloc[-2], swing_lows.iloc[-1]
        current_close = float(df_15m["close"].iloc[-1])

        # Sequence check: Higher Highs (HH) & Higher Lows (HL) vs Lower Highs (LH) & Lower Lows (LL)
        is_hh = sh2 > sh1
        is_hl = sl2 > sl1
        is_lh = sh2 < sh1
        is_ll = sl2 < sl1

        bos = False
        choch = False
        structure_name = "ranging"
        trend_state = "ranging"

        if is_hh and is_hl:
            trend_state = "uptrend"
            if current_close > sh2:
                bos = True
                structure_name = "bullish_bos"
            elif current_close < sl2:
                choch = True
                structure_name = "bearish_choch"
            else:
                structure_name = "bullish_continuation"
        elif is_lh and is_ll:
            trend_state = "downtrend"
            if current_close < sl2:
                bos = True
                structure_name = "bearish_bos"
            elif current_close > sh2:
                choch = True
                structure_name = "bullish_choch"
            else:
                structure_name = "bearish_continuation"
        elif is_hh and is_ll:
            # Expanding volatility
            structure_name = "expanding"
        else:
            structure_name = "ranging"

        # Find Order Blocks (Demand / Supply zones)
        order_block = cls._find_order_block(df_15m, trend_state, sh2, sl2)

        return StructureAnalysis(
            structure=structure_name,
            bos=bos,
            choch=choch,
            order_block=order_block,
            last_swing_high=float(sh2),
            last_swing_low=float(sl2),
            trend_state=trend_state,
        )

    @staticmethod
    def _find_order_block(
        df: pd.DataFrame, trend_state: str, swing_high: float, swing_low: float
    ) -> Optional[OrderBlock]:
        """Identify Order Block zones (last opposing candle before structural break)."""
        if len(df) < 15:
            return None

        current_price = float(df["close"].iloc[-1])

        if trend_state == "uptrend":
            # Demand Zone: last bearish candle before impulse breakout
            for i in range(len(df) - 3, max(0, len(df) - 25), -1):
                c = df.iloc[i]
                if c["close"] < c["open"]:  # Bearish candle
                    # Check if subsequent candles broke higher
                    next_highs = df["high"].iloc[i + 1 : len(df)].max()
                    if next_highs >= swing_high:
                        ob_low = float(c["low"])
                        ob_high = float(c["high"])
                        retested = ob_low <= current_price <= ob_high * 1.005
                        return OrderBlock(
                            type="bullish",
                            low=ob_low,
                            high=ob_high,
                            candle_idx=i,
                            is_retested=retested,
                        )

        elif trend_state == "downtrend":
            # Supply Zone: last bullish candle before breakdown
            for i in range(len(df) - 3, max(0, len(df) - 25), -1):
                c = df.iloc[i]
                if c["close"] > c["open"]:  # Bullish candle
                    next_lows = df["low"].iloc[i + 1 : len(df)].min()
                    if next_lows <= swing_low:
                        ob_low = float(c["low"])
                        ob_high = float(c["high"])
                        retested = ob_low * 0.995 <= current_price <= ob_high
                        return OrderBlock(
                            type="bearish",
                            low=ob_low,
                            high=ob_high,
                            candle_idx=i,
                            is_retested=retested,
                        )

        return None
