"""Pure analysis of one symbol at one moment: ``analyze_frame`` (no I/O, no wall clock).

The live scanner and the replay engine both call :func:`analyze_frame`; they differ only in where the candles come
from and what ``as_of`` is. Rules:

* Only CLOSED candles take part. A candle is closed at ``as_of`` if ``open_time + interval <= as_of``;
  :func:`closed_only` enforces this on every frame, so a caller cannot leak the forming candle or the future.
* Everything that used to read the clock (session liquidity adjustment, session mode, weekday) takes ``as_of``.
* Market data (funding, open interest, liquidations, BTC) arrives in :class:`AnalysisContext`, as of ``as_of``.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd
import pandas_ta as ta

from shared.cards.card_v1 import CONFLUENCE_TOTAL, CardInputs
from shared.session_mode import get_auto_mode

from signal_generator.config import service_config
from signal_generator.direction import DirectionDetector
from signal_generator.filters.correlation import DirectionalBTCCorrelation
from signal_generator.filters.liquidation import LiquidationAnalyzer
from signal_generator.filters.session_filter import SessionLiquidityFilter
from signal_generator.indicators.candlesticks import CandlestickPatternDetector
from signal_generator.indicators.structure import MarketStructureAnalyzer, OrderBlock
from signal_generator.indicators.volatility import VolatilityAnalyzer, VolatilityMetrics
from signal_generator.scoring import WeightedScoringEngine

INTERVAL_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}
BARS_PER_DAY_15M = 96
INDICATOR_WINDOW = 200  # bars used for indicators/regime/structure (same as the original live scanner)
PERCENTILE_WINDOW_DAYS = 30  # ATR percentile and BTC correlation look back this far when data allows
PERCENTILE_WINDOW_BARS = PERCENTILE_WINDOW_DAYS * BARS_PER_DAY_15M  # 2880 x 15m bars
# Candle windows analyze_frame looks at (closed candles only). It trims to them itself, so the result does not
# depend on how many extra candles the caller happens to pass (live fetches one more for the forming candle).
WINDOW_15M = PERCENTILE_WINDOW_BARS
WINDOW_1H = 60
WINDOW_4H = 50
WINDOW_BTC_15M = PERCENTILE_WINDOW_BARS
WINDOW_BTC_1H = 100


@dataclass
class AnalysisContext:
    """Everything analyze_frame needs besides the symbol's own candles."""

    symbol: str
    as_of: datetime  # aware UTC; boundary of the last closed 15m candle (= signal_ts)
    funding_rate: Optional[float] = None  # last settled funding rate at as_of
    open_interest: Optional[float] = None
    open_interest_4h_ago: Optional[float] = None
    liquidations: Optional[dict] = None  # {"long_liquidation": usd, "short_liquidation": usd} over the last 1h, or None
    df_btc_15m: Optional[pd.DataFrame] = None
    df_btc_1h: Optional[pd.DataFrame] = None
    tick_size: Optional[float] = None
    dry_run: bool = True  # enables the wick-based liquidation estimate when no liquidation data exists
    min_confidence: float = field(default_factory=lambda: service_config.min_confidence)
    min_confluence: int = field(default_factory=lambda: service_config.min_confluence)
    trading_timezone: str = "Asia/Almaty"


@dataclass
class AnalysisResult:
    """Result of symbol analysis."""
    symbol: str
    direction: str  # long/short
    confidence: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    technical_score: float
    reasoning: str
    indicators: dict
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    market_context: Optional[dict] = None
    news_sentiment: Optional[str] = None
    news_titles: Optional[list] = None
    market_structure: Optional[str] = None
    bos: Optional[bool] = None
    choch: Optional[bool] = None
    open_interest: Optional[float] = None
    long_liquidation_4h: Optional[float] = None
    short_liquidation_4h: Optional[float] = None
    btc_correlation: Optional[str] = None
    confluences: Optional[list[str]] = None
    order_block: Optional[dict] = None
    market_regime: Optional[str] = None
    candlestick_patterns: Optional[list[str]] = None
    volatility_metrics: Optional[dict] = None
    direction_factors: Optional[dict] = None
    signal_ts: Optional[datetime] = None
    btc_correlation_value: Optional[float] = None  # signed
    card_inputs: Optional[CardInputs] = None


# ---- candle helpers ---------------------------------------------------------------------------------------

def to_utc_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def floor_to_15m(dt: datetime) -> datetime:
    dt = dt.astimezone(timezone.utc)
    return dt.replace(minute=dt.minute - dt.minute % 15, second=0, microsecond=0)


def closed_only(df: Optional[pd.DataFrame], interval: str, as_of: datetime) -> Optional[pd.DataFrame]:
    """Drop every candle that has not closed by ``as_of`` (forming candle, anything from the future)."""
    if df is None or len(df) == 0:
        return df
    limit = to_utc_ms(as_of)
    return df[df["open_time"] + INTERVAL_MS[interval] <= limit].reset_index(drop=True)


# ---- indicators -------------------------------------------------------------------------------------------

def _f(v) -> float:
    try:
        if pd.isna(v):
            return 0.0
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _col(dframe, prefix: str):
    if dframe is None:
        return None
    for c in dframe.columns:
        if str(c).startswith(prefix):
            return c
    return None


def calculate_indicators(df: pd.DataFrame) -> dict:
    """Technical indicators of the latest bar (pandas-ta)."""
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]
    rsi = ta.rsi(close, length=14)
    macd = ta.macd(close, fast=12, slow=26, signal=9)
    ema_20, ema_50, ema_200 = ta.ema(close, length=20), ta.ema(close, length=50), ta.ema(close, length=200)
    bb = ta.bbands(close, length=20, std=2)
    atr = ta.atr(high, low, close, length=14)
    vol_sma = ta.sma(volume, length=20)

    return {
        "rsi": _f(rsi.iloc[-1]) if rsi is not None and not rsi.empty else 50.0,
        "macd": _f(macd[_col(macd, "MACD_")].iloc[-1]) if macd is not None and _col(macd, "MACD_") else 0.0,
        "macd_signal": _f(macd[_col(macd, "MACDs_")].iloc[-1]) if macd is not None and _col(macd, "MACDs_") else 0.0,
        "macd_hist": _f(macd[_col(macd, "MACDh_")].iloc[-1]) if macd is not None and _col(macd, "MACDh_") else 0.0,
        "ema_20": _f(ema_20.iloc[-1]) if ema_20 is not None and not ema_20.empty else _f(close.iloc[-1]),
        "ema_50": _f(ema_50.iloc[-1]) if ema_50 is not None and not ema_50.empty else _f(close.iloc[-1]),
        "ema_200": _f(ema_200.iloc[-1]) if ema_200 is not None and not ema_200.empty else _f(close.iloc[-1]),
        "bb_upper": _f(bb[_col(bb, "BBU_")].iloc[-1]) if bb is not None and _col(bb, "BBU_") else _f(close.iloc[-1]),
        "bb_lower": _f(bb[_col(bb, "BBL_")].iloc[-1]) if bb is not None and _col(bb, "BBL_") else _f(close.iloc[-1]),
        "bb_middle": _f(bb[_col(bb, "BBM_")].iloc[-1]) if bb is not None and _col(bb, "BBM_") else _f(close.iloc[-1]),
        "atr": _f(atr.iloc[-1]) if atr is not None and not atr.empty else 0.0,
        "volume_sma": _f(vol_sma.iloc[-1]) if vol_sma is not None and not vol_sma.empty else _f(volume.iloc[-1]),
        "current_volume": _f(volume.iloc[-1]),
    }


def determine_higher_tf_trend(df_1h: Optional[pd.DataFrame], df_4h: Optional[pd.DataFrame]) -> Optional[str]:
    """Higher timeframe trend alignment from 1h and 4h klines (aligned_bullish / aligned_bearish / mixed)."""
    trend_1h = trend_4h = None
    if df_1h is not None and len(df_1h) >= 20:
        trend_1h = "bullish" if ta.ema(df_1h["close"], length=20).iloc[-1] > ta.ema(df_1h["close"], length=50).iloc[-1] else "bearish"
    if df_4h is not None and len(df_4h) >= 20:
        trend_4h = "bullish" if ta.ema(df_4h["close"], length=20).iloc[-1] > ta.ema(df_4h["close"], length=50).iloc[-1] else "bearish"
    if trend_1h and trend_4h:
        return f"aligned_{trend_1h}" if trend_1h == trend_4h else "mixed"
    return trend_1h or trend_4h


def btc_macro_trend(df: Optional[pd.DataFrame], min_bars: int = 30) -> str:
    """bullish if close > EMA20 > EMA50, bearish if close < EMA20 < EMA50, else neutral."""
    if df is None or len(df) < min_bars:
        return "neutral"
    close = df["close"]
    ema_20, ema_50 = ta.ema(close, length=20).iloc[-1], ta.ema(close, length=50).iloc[-1]
    last = close.iloc[-1]
    if last > ema_20 > ema_50:
        return "bullish"
    if last < ema_20 < ema_50:
        return "bearish"
    return "neutral"


def calculate_adaptive_risk_levels(
    df: pd.DataFrame,
    direction: str,
    vol_metrics: VolatilityMetrics,
    order_block: Optional[OrderBlock] = None,
) -> tuple[float, float, float, float]:
    """Entry, stop loss, take profit and R:R from ATR and order blocks."""
    entry = float(df["close"].iloc[-1])
    sl_distance = vol_metrics.atr * vol_metrics.sl_multiplier

    if direction == "long":
        stop_loss = entry - sl_distance
        if order_block and order_block.type == "bullish" and order_block.low < entry:
            ob_sl = order_block.low * 0.998
            if abs(entry - ob_sl) <= sl_distance * 1.5:
                stop_loss = ob_sl
        take_profit = entry + ((entry - stop_loss) * vol_metrics.min_risk_reward)
    else:
        stop_loss = entry + sl_distance
        if order_block and order_block.type == "bearish" and order_block.high > entry:
            ob_sl = order_block.high * 1.002
            if abs(ob_sl - entry) <= sl_distance * 1.5:
                stop_loss = ob_sl
        take_profit = entry - ((stop_loss - entry) * vol_metrics.min_risk_reward)

    risk = abs(entry - stop_loss)
    reward = abs(take_profit - entry)
    rr_ratio = (reward / risk) if risk > 0 else vol_metrics.min_risk_reward
    return entry, stop_loss, take_profit, rr_ratio


# ---- card features ----------------------------------------------------------------------------------------

def _tf_trend_label(df: Optional[pd.DataFrame]) -> str:
    """bullish / bearish by EMA20 vs EMA50; neutral when they are within 0.1% of price or data is missing."""
    if df is None or len(df) < 50:
        return "neutral"
    ema_20, ema_50 = ta.ema(df["close"], length=20).iloc[-1], ta.ema(df["close"], length=50).iloc[-1]
    if pd.isna(ema_20) or pd.isna(ema_50):
        return "neutral"
    if abs(ema_20 - ema_50) / float(df["close"].iloc[-1]) < 0.001:
        return "neutral"
    return "bullish" if ema_20 > ema_50 else "bearish"


def _percentile_atr(df_full: pd.DataFrame) -> tuple[Optional[float], Optional[int]]:
    """Percentile of the current ATR% among the ATR% values of the last <= 30 days."""
    atr = ta.atr(df_full["high"], df_full["low"], df_full["close"], length=14)
    if atr is None:
        return None, None
    atr_pct = (atr / df_full["close"] * 100).dropna().tail(PERCENTILE_WINDOW_BARS)
    if len(atr_pct) < 30:
        return None, None
    current = float(atr_pct.iloc[-1])
    return round(float((atr_pct < current).mean() * 100), 1), max(1, round(len(atr_pct) / BARS_PER_DAY_15M))


def _aligned_correlation(df_symbol: pd.DataFrame, df_btc: pd.DataFrame) -> Optional[float]:
    """Pearson correlation of 15m log returns, joined on open_time (signed)."""
    merged = pd.merge(
        df_symbol[["open_time", "close"]], df_btc[["open_time", "close"]], on="open_time", suffixes=("_s", "_b")
    ).tail(PERCENTILE_WINDOW_BARS + 1)
    if len(merged) < 50:
        return None
    rs = np.log(merged["close_s"] / merged["close_s"].shift(1)).dropna()
    rb = np.log(merged["close_b"] / merged["close_b"].shift(1)).dropna()
    corr = float(rs.corr(rb))
    return None if np.isnan(corr) else round(corr, 3)


def _corr_label(corr: float) -> str:
    return "high" if abs(corr) >= 0.7 else "medium" if abs(corr) >= 0.3 else "low"


def _btc_alignment(direction: str, corr: Optional[float], btc_trend_1h: str, symbol: str) -> str:
    """Does BTC's trend favour the trade? Negative correlation inverts the expectation (see filters/correlation)."""
    if btc_trend_1h == "neutral":
        return "neutral"
    expected_up = btc_trend_1h == "bullish"
    if symbol.upper() != "BTCUSDT":
        if corr is None or abs(corr) < 0.3:
            return "neutral"
        if corr < 0:
            expected_up = not expected_up
    return "aligned" if (direction == "long") == expected_up else "opposed"


CONFLUENCE_IDS = {
    "EMA Alignment Confirmed": "ema_alignment",
    "RSI Momentum In Favor": "rsi_momentum",
    "MACD Direction Aligned": "macd_aligned",
    "Higher TF Trend Aligned (1h/4h)": "htf_aligned",
    "Funding Rate Favorable": "funding_favorable",
}


def confluence_id(text: str) -> str:
    if text in CONFLUENCE_IDS:
        return CONFLUENCE_IDS[text]
    if text.startswith("Volume Expansion"):
        return "volume_expansion"
    if text.startswith("Market Structure"):
        return "market_structure"
    return text.lower().replace(" ", "_")


def _opt_float(ctx_value: Optional[float]) -> Optional[float]:
    return None if ctx_value is None else float(ctx_value)


# ---- the analysis -----------------------------------------------------------------------------------------

def analyze_frame(
    df_15m: pd.DataFrame,
    df_1h: Optional[pd.DataFrame],
    df_4h: Optional[pd.DataFrame],
    ctx: AnalysisContext,
) -> Optional[AnalysisResult]:
    """Analyse one symbol as of ``ctx.as_of``; None when there is no qualifying setup.

    Inputs may contain unclosed/future candles; they are removed here. No I/O and no clock access.
    """
    as_of = ctx.as_of
    symbol = ctx.symbol
    def window(df, interval, length):
        df = closed_only(df, interval, as_of)
        return df.tail(length).reset_index(drop=True) if df is not None else None

    full_15m = window(df_15m, "15m", WINDOW_15M)
    df_1h = window(df_1h, "1h", WINDOW_1H)
    df_4h = window(df_4h, "4h", WINDOW_4H)
    if full_15m is None or len(full_15m) < 50:
        return None
    df_btc_15m = window(ctx.df_btc_15m, "15m", WINDOW_BTC_15M)
    df_btc_1h = window(ctx.df_btc_1h, "1h", WINDOW_BTC_1H)

    df = full_15m.tail(INDICATOR_WINDOW).reset_index(drop=True)  # indicator window, as in the original scanner

    vol_metrics = VolatilityAnalyzer.analyze(df)
    if vol_metrics.market_regime == "choppy":  # cheapest rejection first (does not change any result)
        return None

    indicators = calculate_indicators(df)
    higher_tf = determine_higher_tf_trend(df_1h, df_4h)

    structure_res = MarketStructureAnalyzer.analyze_structure(df, df_1h)

    dir_res = DirectionDetector.determine_direction(
        indicators=indicators, df=df, market_structure=structure_res.structure, higher_tf_trend=higher_tf
    )
    if not dir_res.direction:
        return None
    direction = dir_res.direction

    if structure_res.bos and not structure_res.choch:
        if direction == "long" and "bearish" in structure_res.structure:
            return None
        if direction == "short" and "bullish" in structure_res.structure:
            return None

    is_near_ob = bool(structure_res.order_block and structure_res.order_block.is_retested)
    patterns = CandlestickPatternDetector.detect_patterns(df, near_key_level=is_near_ob)
    pattern_bonus = sum(
        p.confidence_bonus
        for p in patterns
        if (direction == "long" and p.direction == "bullish") or (direction == "short" and p.direction == "bearish")
    )
    pattern_names = [p.name for p in patterns]

    liq_summary = ctx.liquidations or {"long_liquidation": 0.0, "short_liquidation": 0.0}
    liq_bonus, liq_desc = LiquidationAnalyzer.evaluate_washout(
        df=df, direction=direction, liquidation_data=liq_summary, dry_run=ctx.dry_run
    )

    # BTC context: trend from 1h (as before), correlation from ~30 days of 15m returns joined on time
    btc_trend_1h = btc_macro_trend(df_btc_1h)
    btc_trend_15m = btc_macro_trend(df_btc_15m, min_bars=50)
    if df_btc_15m is not None and len(df_btc_15m) > 0:
        corr_val = _aligned_correlation(full_15m, df_btc_15m)
        if symbol.upper() == "BTCUSDT":
            corr_val = 1.0
        btc_adj, btc_desc = DirectionalBTCCorrelation.evaluate_adjustment(
            symbol=symbol, direction=direction, correlation=0.5 if corr_val is None else corr_val, btc_trend=btc_trend_1h
        )
        btc_corr_label = "exempt" if symbol.upper() == "BTCUSDT" else (_corr_label(corr_val) if corr_val is not None else "medium")
    else:
        corr_val = None
        btc_adj, btc_desc = 0.0, "BTC correlation neutral"
        btc_corr_label = "medium"

    scoring_res = WeightedScoringEngine.evaluate(
        df=df,
        indicators=indicators,
        direction=direction,
        higher_tf_trend=higher_tf,
        market_structure=structure_res.structure,
        funding_rate=ctx.funding_rate,
        oi_data={"open_interest": ctx.open_interest or 0.0},  # None (unknown) must not crash the scorer
        min_confluence=ctx.min_confluence,
    )
    if not scoring_res.confluence_passed:
        return None

    confidence = scoring_res.total_score + btc_adj + liq_bonus + pattern_bonus + dir_res.confidence_factor * 5.0
    session_threshold_adj, session_desc = SessionLiquidityFilter.get_session_adjustment(as_of)
    effective_min_confidence = ctx.min_confidence + session_threshold_adj
    confidence = max(0.0, min(100.0, confidence))
    if confidence < effective_min_confidence:
        return None

    entry, sl, tp, rr_ratio = calculate_adaptive_risk_levels(df, direction, vol_metrics, structure_res.order_block)

    reasoning_parts = [
        f"{dir_res.summary}",
        f"Score: {scoring_res.total_score:.1f} ({', '.join(scoring_res.confluences)})",
        f"Regime: {vol_metrics.market_regime.upper()} (ADX {vol_metrics.adx})",
    ]
    if pattern_names:
        reasoning_parts.append(f"Patterns: {', '.join(pattern_names)}")
    if structure_res.order_block:
        ob = structure_res.order_block
        reasoning_parts.append(f"OB: {ob.type} [{ob.low:.4f} - {ob.high:.4f}]")
    reasoning_parts.append(btc_desc)
    if liq_desc != "No liquidation cascade detected":
        reasoning_parts.append(liq_desc)
    reasoning_parts.append(session_desc)
    reasoning = " | ".join(reasoning_parts)

    ob_dict = (
        {
            "type": structure_res.order_block.type,
            "low": structure_res.order_block.low,
            "high": structure_res.order_block.high,
            "is_retested": structure_res.order_block.is_retested,
        }
        if structure_res.order_block
        else None
    )

    card_inputs = _build_card_inputs(
        ctx=ctx, full_15m=full_15m, df=df, df_1h=df_1h, df_4h=df_4h, direction=direction, indicators=indicators,
        vol_metrics=vol_metrics, structure_res=structure_res, entry=entry, sl=sl, tp=tp, rr=rr_ratio,
        technical_score=scoring_res.total_score, confluences=scoring_res.confluences, corr_val=corr_val,
        btc_corr_label=btc_corr_label, btc_trend_15m=btc_trend_15m, btc_trend_1h=btc_trend_1h,
        has_btc=df_btc_15m is not None and len(df_btc_15m) > 0,
        has_btc_1h=df_btc_1h is not None and len(df_btc_1h) >= 30,
        structure_tf="1h" if df_1h is not None and len(df_1h) >= 30 else "15m",
    )

    long_liq = (ctx.liquidations or {}).get("long_liquidation")
    short_liq = (ctx.liquidations or {}).get("short_liquidation")
    return AnalysisResult(
        symbol=symbol,
        direction=direction,
        confidence=round(confidence, 1),
        entry_price=round(entry, 6),
        stop_loss=round(sl, 6),
        take_profit=round(tp, 6),
        risk_reward_ratio=round(rr_ratio, 2),
        technical_score=round(scoring_res.total_score, 1),
        reasoning=reasoning,
        indicators=indicators,
        higher_tf_trend=higher_tf,
        funding_rate=_opt_float(ctx.funding_rate),
        market_structure=structure_res.structure,
        bos=structure_res.bos,
        choch=structure_res.choch,
        open_interest=_opt_float(ctx.open_interest),
        long_liquidation_4h=long_liq,
        short_liquidation_4h=short_liq,
        btc_correlation=btc_corr_label,
        confluences=scoring_res.confluences,
        order_block=ob_dict,
        market_regime=vol_metrics.market_regime,
        candlestick_patterns=pattern_names,
        volatility_metrics={
            "atr": vol_metrics.atr,
            "atr_percentile": vol_metrics.atr_percentile,
            "bb_width": vol_metrics.bb_width,
            "is_squeeze": vol_metrics.is_squeeze,
            "adx": vol_metrics.adx,
            "sl_multiplier": vol_metrics.sl_multiplier,
        },
        direction_factors=dir_res.factors,
        signal_ts=as_of,
        btc_correlation_value=corr_val,
        card_inputs=card_inputs,
    )


def _build_card_inputs(
    *, ctx, full_15m, df, df_1h, df_4h, direction, indicators, vol_metrics, structure_res, entry, sl, tp, rr,
    technical_score, confluences, corr_val, btc_corr_label, btc_trend_15m, btc_trend_1h, has_btc, has_btc_1h,
    structure_tf,
) -> CardInputs:
    close = float(df["close"].iloc[-1])
    ema_20, ema_50, ema_200 = indicators["ema_20"], indicators["ema_50"], indicators["ema_200"]
    ema_alignment = "bullish" if ema_20 > ema_50 > ema_200 else "bearish" if ema_20 < ema_50 < ema_200 else "mixed"

    rsi_series = ta.rsi(df["close"], length=14)
    rsi_6_ago = float(rsi_series.iloc[-7]) if rsi_series is not None and len(rsi_series) >= 7 and not pd.isna(rsi_series.iloc[-7]) else None

    macd = ta.macd(df["close"], fast=12, slow=26, signal=9)
    hist_col = _col(macd, "MACDh_")
    macd_hist_prev = float(macd[hist_col].iloc[-2]) if hist_col and len(macd) >= 2 and not pd.isna(macd[hist_col].iloc[-2]) else None

    stoch_rsi = None
    try:
        stoch = ta.stochrsi(df["close"], length=14)
        k_col = [c for c in stoch.columns if "k" in str(c).lower()][0]
        value = stoch[k_col].iloc[-1]
        stoch_rsi = None if pd.isna(value) else float(value)
    except Exception:
        pass

    atr_percentile, atr_days = _percentile_atr(full_15m)
    bb_state = "squeeze" if vol_metrics.is_squeeze else ("wide" if vol_metrics.bb_width_percentile > 80 else "normal")

    vol_sma = indicators["volume_sma"]
    volume_ratio = (indicators["current_volume"] / vol_sma) if vol_sma > 0 else None
    obv = ta.obv(df["close"], df["volume"])
    obv_trend = "flat"
    if obv is not None and len(obv) > 21:
        delta = float(obv.iloc[-1] - obv.iloc[-21])
        obv_trend = "rising" if delta > 0 else "falling" if delta < 0 else "flat"
    quote_volume_24h = float(full_15m["quote_volume"].tail(BARS_PER_DAY_15M).sum()) if "quote_volume" in full_15m.columns else None

    oi_change = None
    if ctx.open_interest and ctx.open_interest_4h_ago:
        oi_change = round((ctx.open_interest / ctx.open_interest_4h_ago - 1.0) * 100, 2)
    liq_total = liq_short_share = None
    if ctx.liquidations is not None:
        long_l = float(ctx.liquidations.get("long_liquidation") or 0.0)
        short_l = float(ctx.liquidations.get("short_liquidation") or 0.0)
        liq_total = long_l + short_l
        liq_short_share = round(short_l / liq_total * 100, 1) if liq_total > 0 else None

    return CardInputs(
        symbol=ctx.symbol,
        direction=direction,
        signal_ts=ctx.as_of.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        entry=entry,
        stop_loss=sl,
        take_profit=tp,
        risk_reward=rr,
        tick_size=ctx.tick_size,
        session_mode=get_auto_mode(ctx.as_of).upper(),
        timezone=ctx.trading_timezone,
        ema_alignment=ema_alignment,
        htf_1h=_tf_trend_label(df_1h),
        htf_4h=_tf_trend_label(df_4h),
        adx=vol_metrics.adx,
        adx_regime=vol_metrics.market_regime,
        rsi=indicators["rsi"],
        rsi_6_ago=rsi_6_ago,
        macd_hist=indicators["macd_hist"],
        macd_hist_prev=macd_hist_prev,
        stoch_rsi=stoch_rsi,
        atr_pct=(indicators["atr"] / close * 100) if close else None,
        atr_percentile=atr_percentile,
        atr_percentile_days=atr_days,
        bb_state=bb_state,
        volume_ratio=volume_ratio,
        obv_trend=obv_trend,
        quote_volume_24h=quote_volume_24h,
        structure_tf=structure_tf,
        structure_state=structure_res.structure,
        bos=structure_res.bos,
        choch=structure_res.choch,
        swing_high=structure_res.last_swing_high,
        swing_low=structure_res.last_swing_low,
        funding_rate=ctx.funding_rate,
        oi_change_4h_pct=oi_change,
        liq_total_usd=liq_total,
        liq_short_share_pct=liq_short_share,
        btc_trend_15m=btc_trend_15m if has_btc else None,
        btc_trend_1h=btc_trend_1h if has_btc_1h else None,
        btc_corr=corr_val,
        btc_corr_label=("self" if ctx.symbol.upper() == "BTCUSDT" else btc_corr_label) if corr_val is not None else None,
        btc_alignment=_btc_alignment(direction, corr_val, btc_trend_1h, ctx.symbol) if has_btc else None,
        technical_score=technical_score,
        confluences=[confluence_id(c) for c in confluences],
        confluence_total=CONFLUENCE_TOTAL,
    )
