"""Technical analysis indicators using pandas-ta."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import pandas_ta as ta

from binance_bot.core.logger import logger


@dataclass
class TechnicalIndicators:
    """Container for technical indicators."""
    rsi: Optional[float] = None
    rsi_signal: Optional[str] = None  # overbought, oversold, neutral

    macd: Optional[float] = None
    macd_signal: Optional[float] = None
    macd_histogram: Optional[float] = None
    macd_trend: Optional[str] = None  # bullish, bearish, neutral

    ema_20: Optional[float] = None
    ema_50: Optional[float] = None
    ema_200: Optional[float] = None
    ema_trend: Optional[str] = None  # bullish_alignment, bearish_alignment, mixed

    bb_upper: Optional[float] = None
    bb_middle: Optional[float] = None
    bb_lower: Optional[float] = None
    bb_position: Optional[str] = None  # upper, middle, lower
    bb_squeeze: Optional[bool] = None

    atr: Optional[float] = None
    atr_percent: Optional[float] = None

    volume_sma: Optional[float] = None
    volume_trend: Optional[str] = None  # above_average, below_average

    support_level: Optional[float] = None
    resistance_level: Optional[float] = None

    trend: Optional[str] = None  # uptrend, downtrend, sideways
    trend_strength: Optional[float] = None


def calculate_indicators(df: pd.DataFrame) -> TechnicalIndicators:
    """Calculate all technical indicators for a dataframe."""
    indicators = TechnicalIndicators()

    if len(df) < 50:
        logger.warning("Not enough data for indicators", rows=len(df))
        return indicators

    try:
        # RSI (14 periods)
        rsi = ta.rsi(df["close"], length=14)
        indicators.rsi = rsi.iloc[-1] if not rsi.empty else None

        if indicators.rsi:
            if indicators.rsi > 70:
                indicators.rsi_signal = "overbought"
            elif indicators.rsi < 30:
                indicators.rsi_signal = "oversold"
            else:
                indicators.rsi_signal = "neutral"

        # MACD (column names vary across pandas-ta versions)
        macd = ta.macd(df["close"], fast=12, slow=26, signal=9)
        if macd is not None and not macd.empty:
            macd_col = next(
                (c for c in macd.columns if c.startswith("MACD_") and not c.startswith(("MACDs_", "MACDh_"))),
                None,
            )
            macd_sig_col = next((c for c in macd.columns if c.startswith("MACDs_")), None)
            macd_hist_col = next((c for c in macd.columns if c.startswith("MACDh_")), None)

            if macd_col:
                indicators.macd = macd[macd_col].iloc[-1]
            if macd_sig_col:
                indicators.macd_signal = macd[macd_sig_col].iloc[-1]
            if macd_hist_col:
                indicators.macd_histogram = macd[macd_hist_col].iloc[-1]

            if indicators.macd_histogram > 0 and indicators.macd > indicators.macd_signal:
                indicators.macd_trend = "bullish"
            elif indicators.macd_histogram < 0 and indicators.macd < indicators.macd_signal:
                indicators.macd_trend = "bearish"
            else:
                indicators.macd_trend = "neutral"

        # EMAs
        ema_20 = ta.ema(df["close"], length=20)
        ema_50 = ta.ema(df["close"], length=50)
        ema_200 = ta.ema(df["close"], length=200)

        indicators.ema_20 = ema_20.iloc[-1] if not ema_20.empty else None
        indicators.ema_50 = ema_50.iloc[-1] if not ema_50.empty else None
        indicators.ema_200 = ema_200.iloc[-1] if not ema_200.empty and len(df) >= 200 else None

        # EMA trend analysis
        if indicators.ema_20 and indicators.ema_50:
            if indicators.ema_20 > indicators.ema_50:
                if indicators.ema_200 and indicators.ema_50 > indicators.ema_200:
                    indicators.ema_trend = "bullish_alignment"
                else:
                    indicators.ema_trend = "short_bullish"
            else:
                if indicators.ema_200 and indicators.ema_50 < indicators.ema_200:
                    indicators.ema_trend = "bearish_alignment"
                else:
                    indicators.ema_trend = "short_bearish"

        # Bollinger Bands (column names vary across pandas-ta versions)
        bb = ta.bbands(df["close"], length=20, std=2)
        if bb is not None and not bb.empty:
            bb_upper_col = next((c for c in bb.columns if c.startswith("BBU")), None)
            bb_middle_col = next((c for c in bb.columns if c.startswith("BBM")), None)
            bb_lower_col = next((c for c in bb.columns if c.startswith("BBL")), None)

            if bb_upper_col:
                indicators.bb_upper = bb[bb_upper_col].iloc[-1]
            if bb_middle_col:
                indicators.bb_middle = bb[bb_middle_col].iloc[-1]
            if bb_lower_col:
                indicators.bb_lower = bb[bb_lower_col].iloc[-1]

            current_price = df["close"].iloc[-1]
            if indicators.bb_upper is not None and indicators.bb_lower is not None:
                bb_range = indicators.bb_upper - indicators.bb_lower

                if bb_range > 0:
                    bb_percent = (current_price - indicators.bb_lower) / bb_range
                    if bb_percent > 0.8:
                        indicators.bb_position = "upper"
                    elif bb_percent < 0.2:
                        indicators.bb_position = "lower"
                    else:
                        indicators.bb_position = "middle"

                # Bollinger Squeeze (low volatility)
                if bb_upper_col and bb_lower_col and len(bb) > 20:
                    historical_range = (bb[bb_upper_col] - bb[bb_lower_col]).iloc[-20:].mean()
                    indicators.bb_squeeze = bb_range < historical_range * 0.6

        # ATR (Average True Range) for volatility
        atr = ta.atr(df["high"], df["low"], df["close"], length=14)
        if atr is not None and not atr.empty:
            indicators.atr = atr.iloc[-1]
            current_price = df["close"].iloc[-1]
            indicators.atr_percent = (indicators.atr / current_price) * 100 if current_price > 0 else None

        # Volume analysis
        if "volume" in df.columns:
            volume_sma = df["volume"].rolling(20).mean()
            indicators.volume_sma = volume_sma.iloc[-1] if not volume_sma.empty else None

            current_volume = df["volume"].iloc[-1]
            if indicators.volume_sma and indicators.volume_sma > 0:
                volume_ratio = current_volume / indicators.volume_sma
                indicators.volume_trend = "above_average" if volume_ratio > 1.2 else "below_average"

        # Support and Resistance levels (using pivot points)
        pivot_high = df["high"].rolling(window=10, center=True).max()
        pivot_low = df["low"].rolling(window=10, center=True).min()

        # Get recent swing highs and lows
        recent_highs = df["high"][df["high"] == pivot_high].iloc[-5:]
        recent_lows = df["low"][df["low"] == pivot_low].iloc[-5:]

        if not recent_highs.empty:
            indicators.resistance_level = recent_highs.mean()
        if not recent_lows.empty:
            indicators.support_level = recent_lows.mean()

        # Overall trend determination
        indicators = determine_trend(df, indicators)

    except Exception as e:
        logger.error("Error calculating indicators", error=str(e))

    return indicators


def determine_trend(df: pd.DataFrame, indicators: TechnicalIndicators) -> TechnicalIndicators:
    """Determine overall trend based on multiple indicators."""
    if len(df) < 20:
        indicators.trend = "insufficient_data"
        return indicators

    scores = {
        "uptrend": 0,
        "downtrend": 0,
        "sideways": 0,
    }

    # Price vs EMAs
    current_price = df["close"].iloc[-1]
    if indicators.ema_20:
        if current_price > indicators.ema_20:
            scores["uptrend"] += 1
        else:
            scores["downtrend"] += 1

    if indicators.ema_50:
        if current_price > indicators.ema_50:
            scores["uptrend"] += 1
        else:
            scores["downtrend"] += 1

    # EMA alignment
    if indicators.ema_trend == "bullish_alignment":
        scores["uptrend"] += 2
    elif indicators.ema_trend == "bearish_alignment":
        scores["downtrend"] += 2

    # MACD
    if indicators.macd_trend == "bullish":
        scores["uptrend"] += 1
    elif indicators.macd_trend == "bearish":
        scores["downtrend"] += 1

    # RSI
    if indicators.rsi_signal == "oversold":
        scores["uptrend"] += 0.5  # Potential reversal up
    elif indicators.rsi_signal == "overbought":
        scores["downtrend"] += 0.5  # Potential reversal down

    # Determine trend
    max_score = max(scores.values())
    if max_score < 1:
        indicators.trend = "sideways"
    elif scores["uptrend"] == max_score:
        indicators.trend = "uptrend"
    else:
        indicators.trend = "downtrend"

    indicators.trend_strength = max_score / 6  # Normalize to 0-1

    return indicators


def find_support_resistance(df: pd.DataFrame, lookback: int = 50) -> Tuple[float, float]:
    """Find support and resistance levels using pivot points."""
    if len(df) < lookback:
        lookback = len(df) // 2

    recent_df = df.tail(lookback)

    # Find local maxima and minima
    highs = recent_df["high"].values
    lows = recent_df["low"].values

    # Simple method: use percentiles
    resistance = np.percentile(highs, 95)
    support = np.percentile(lows, 5)

    return support, resistance


def check_patterns(df: pd.DataFrame) -> Dict[str, bool]:
    """Check for common candlestick patterns."""
    patterns = {}

    if len(df) < 5:
        return patterns

    # Get last few candles
    last = df.iloc[-1]
    prev = df.iloc[-2]
    prev2 = df.iloc[-3] if len(df) > 2 else None

    # Doji
    body_size = abs(last["close"] - last["open"])
    range_size = last["high"] - last["low"]
    patterns["doji"] = body_size < range_size * 0.1 if range_size > 0 else False

    # Hammer
    lower_shadow = min(last["close"], last["open"]) - last["low"]
    upper_shadow = last["high"] - max(last["close"], last["open"])
    patterns["hammer"] = (
        lower_shadow > body_size * 2 and
        upper_shadow < body_size * 0.5 and
        last["close"] > last["open"]  # Bullish confirmation
    )

    # Shooting Star (bearish)
    patterns["shooting_star"] = (
        upper_shadow > body_size * 2 and
        lower_shadow < body_size * 0.5 and
        last["close"] < last["open"]  # Bearish confirmation
    )

    # Engulfing
    if prev2 is not None:
        prev_body = abs(prev["close"] - prev["open"])
        curr_body = body_size

        # Bullish engulfing
        patterns["bullish_engulfing"] = (
            prev["close"] < prev["open"] and  # Previous bearish
            last["close"] > last["open"] and   # Current bullish
            last["open"] < prev["close"] and
            last["close"] > prev["open"] and
            curr_body > prev_body
        )

        # Bearish engulfing
        patterns["bearish_engulfing"] = (
            prev["close"] > prev["open"] and   # Previous bullish
            last["close"] < last["open"] and   # Current bearish
            last["open"] > prev["close"] and
            last["close"] < prev["open"] and
            curr_body > prev_body
        )

    return patterns


def calculate_risk_levels(
    df: pd.DataFrame,
    indicators: TechnicalIndicators,
    direction: str,
    atr_multiplier: float = 2.0,
) -> Dict[str, float]:
    """Calculate stop loss and take profit levels based on ATR."""
    current_price = df["close"].iloc[-1]
    atr = indicators.atr if indicators.atr else current_price * 0.02

    if direction == "long":
        stop_loss = current_price - (atr * atr_multiplier)
        take_profit = current_price + (atr * atr_multiplier * 2)  # 1:2 risk/reward
    else:
        stop_loss = current_price + (atr * atr_multiplier)
        take_profit = current_price - (atr * atr_multiplier * 2)

    return {
        "entry": current_price,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "risk_amount": abs(current_price - stop_loss),
        "reward_amount": abs(take_profit - current_price),
        "risk_reward_ratio": 2.0,
    }


def find_swing_points(df: pd.DataFrame, window: int = 5) -> Dict[str, List[int]]:
    """Find swing highs and lows in price action.

    A swing high is a high that is higher than N bars before and after.
    A swing low is a low that is lower than N bars before and after.

    Returns:
        Dict with "swing_highs" and "swing_lows" indices
    """
    if len(df) < window * 2 + 1:
        return {"swing_highs": [], "swing_lows": []}

    swing_highs = []
    swing_lows = []

    for i in range(window, len(df) - window):
        # Check for swing high
        high = df["high"].iloc[i]
        if all(high > df["high"].iloc[i-j] for j in range(1, window+1)) and \
           all(high > df["high"].iloc[i+j] for j in range(1, window+1)):
            swing_highs.append(i)

        # Check for swing low
        low = df["low"].iloc[i]
        if all(low < df["low"].iloc[i-j] for j in range(1, window+1)) and \
           all(low < df["low"].iloc[i+j] for j in range(1, window+1)):
            swing_lows.append(i)

    return {"swing_highs": swing_highs, "swing_lows": swing_lows}


def analyze_market_structure(df: pd.DataFrame, lookback: int = 50) -> Dict:
    """Analyze market structure for BOS (Break of Structure) and CHoCH (Change of Character).

    BOS: Price breaks above previous swing high (bullish) or below swing low (bearish)
         indicating trend continuation.
    CHoCH: Price breaks below previous swing low in uptrend (bearish CHoCH)
           or above swing high in downtrend (bullish CHoCH)
           indicating trend reversal.

    Returns:
        Dict with structure analysis
    """
    if len(df) < lookback:
        return {"structure": "unknown", "bos": False, "choch": False}

    recent_df = df.tail(lookback)
    swing_points = find_swing_points(recent_df, window=3)

    if not swing_points["swing_highs"] or not swing_points["swing_lows"]:
        return {"structure": "unknown", "bos": False, "choch": False}

    # Get recent significant swings
    recent_highs = [recent_df["high"].iloc[i] for i in swing_points["swing_highs"][-3:]]
    recent_lows = [recent_df["low"].iloc[i] for i in swing_points["swing_lows"][-3:]]

    if len(recent_highs) < 2 or len(recent_lows) < 2:
        return {"structure": "unknown", "bos": False, "choch": False}

    current_price = df["close"].iloc[-1]

    # Determine trend direction from higher highs/lows
    higher_highs = recent_highs[-1] > recent_highs[-2]
    higher_lows = recent_lows[-1] > recent_lows[-2]
    lower_highs = recent_highs[-1] < recent_highs[-2]
    lower_lows = recent_lows[-1] < recent_lows[-2]

    structure = "unknown"
    bos = False
    choch = False

    if higher_highs and higher_lows:
        structure = "uptrend"
        # Check for BOS (broke above previous high)
        bos = current_price > recent_highs[-2]
        # Check for bearish CHoCH (broke below previous low)
        choch = current_price < recent_lows[-2]
    elif lower_highs and lower_lows:
        structure = "downtrend"
        # Check for BOS (broke below previous low)
        bos = current_price < recent_lows[-2]
        # Check for bullish CHoCH (broke above previous high)
        choch = current_price > recent_highs[-2]
    else:
        structure = "consolidation"

    # Calculate structure strength (0-1)
    strength = 0.0
    if structure == "uptrend":
        strength = (recent_highs[-1] - recent_highs[-2]) / recent_highs[-2] if recent_highs[-2] > 0 else 0
    elif structure == "downtrend":
        strength = (recent_lows[-2] - recent_lows[-1]) / recent_lows[-2] if recent_lows[-2] > 0 else 0

    return {
        "structure": structure,
        "bos": bos,
        "choch": choch,
        "strength": min(strength, 1.0),
        "recent_high": recent_highs[-1],
        "recent_low": recent_lows[-1],
        "higher_highs": higher_highs,
        "higher_lows": higher_lows,
        "lower_highs": lower_highs,
        "lower_lows": lower_lows,
    }


def get_higher_tf_trend(exchange, symbol: str, timeframes: List[str] = None) -> Dict:
    """Analyze higher timeframe trends for a symbol.

    Returns dict with trend info for each TF and overall alignment.
    """
    if timeframes is None:
        timeframes = ["1h", "4h"]

    result = {"alignment": "unknown", "timeframes": {}}
    trends = []
    strengths = []

    for tf in timeframes:
        try:
            klines = exchange.get_klines(symbol, interval=tf, limit=100)
            if len(klines) < 50:
                result["timeframes"][tf] = {"trend": "insufficient_data", "strength": 0.0}
                continue

            df = pd.DataFrame(klines)
            indicators = calculate_indicators(df)
            trend = indicators.trend or "unknown"
            strength = indicators.trend_strength or 0.0

            result["timeframes"][tf] = {"trend": trend, "strength": strength}
            trends.append(trend)
            strengths.append(strength)
        except Exception as e:
            logger.error("Error analyzing higher TF", symbol=symbol, timeframe=tf, error=str(e))
            result["timeframes"][tf] = {"trend": "error", "strength": 0.0}

    # Determine alignment
    if len(trends) >= 2:
        if all(t == "uptrend" for t in trends):
            result["alignment"] = "bullish"
        elif all(t == "downtrend" for t in trends):
            result["alignment"] = "bearish"
        elif "uptrend" in trends and "downtrend" in trends:
            result["alignment"] = "conflict"
        elif "uptrend" in trends or "downtrend" in trends:
            result["alignment"] = "mixed"
        else:
            result["alignment"] = "sideways"
    elif len(trends) == 1:
        result["alignment"] = trends[0] if trends[0] in ["uptrend", "downtrend"] else "sideways"

    return result


def get_btc_dominance_trend(exchange) -> Dict:
    """Analyze BTC trend as proxy for overall market sentiment."""
    return get_higher_tf_trend(exchange, "BTCUSDT", timeframes=["1h", "4h"])