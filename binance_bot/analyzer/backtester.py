"""Backtester for historical signal validation."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd

from binance_bot.analyzer.signal_generator import SignalGenerator
from binance_bot.core.config import get_config
from binance_bot.core.exchange_client import BinanceFuturesClient
from binance_bot.core.logger import logger


@dataclass
class BacktestResult:
    """Result of a single backtest trade."""
    symbol: str
    direction: str
    entry_price: float
    stop_loss: float
    take_profit: float
    confidence: float
    entry_time: datetime
    outcome: str  # tp_hit, sl_hit, neutral
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    pnl_percent: float = 0.0
    max_profit_pct: float = 0.0
    max_loss_pct: float = 0.0
    market_structure: Optional[str] = None
    higher_tf_trend: Optional[str] = None


@dataclass
class BacktestSummary:
    """Summary statistics for a backtest run."""
    total_signals: int = 0
    tp_hits: int = 0
    sl_hits: int = 0
    neutrals: int = 0
    win_rate: float = 0.0
    avg_profit: float = 0.0
    avg_loss: float = 0.0
    profit_factor: float = 0.0
    max_drawdown: float = 0.0
    sharpe_ratio: float = 0.0
    results: List[BacktestResult] = field(default_factory=list)

    def calculate_metrics(self):
        """Calculate derived metrics."""
        if self.total_signals == 0:
            return

        self.win_rate = (self.tp_hits / self.total_signals) * 100

        profits = [r.pnl_percent for r in self.results if r.pnl_percent > 0]
        losses = [r.pnl_percent for r in self.results if r.pnl_percent < 0]

        self.avg_profit = sum(profits) / len(profits) if profits else 0
        self.avg_loss = sum(losses) / len(losses) if losses else 0

        gross_profit = sum(profits)
        gross_loss = abs(sum(losses))
        self.profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')


class Backtester:
    """Backtest trading strategy on historical data."""

    def __init__(self, exchange_client: Optional[BinanceFuturesClient] = None):
        """Initialize backtester."""
        self.config = get_config()
        self.exchange = exchange_client or BinanceFuturesClient()
        self.generator = SignalGenerator(self.exchange)

    def run(
        self,
        symbol: str,
        days: int = 30,
        timeframe: str = "15m",
        step_minutes: int = 15,
    ) -> BacktestSummary:
        """Run backtest for a single symbol.

        Args:
            symbol: Trading pair to backtest
            days: Number of days of historical data
            timeframe: Candle timeframe
            step_minutes: How often to check for signals

        Returns:
            BacktestSummary with results
        """
        logger.info(
            "Starting backtest",
            symbol=symbol,
            days=days,
            timeframe=timeframe,
        )

        # Fetch historical data
        end_time = datetime.utcnow()
        start_time = end_time - timedelta(days=days)

        limit = min(1000, int(days * 24 * 60 / 15))  # Max 1000 candles

        try:
            klines = self.exchange.get_klines(
                symbol=symbol,
                interval=timeframe,
                limit=limit,
                start_time=int(start_time.timestamp() * 1000),
                end_time=int(end_time.timestamp() * 1000),
            )
        except Exception as e:
            logger.error("Failed to fetch historical data", symbol=symbol, error=str(e))
            return BacktestSummary()

        if len(klines) < 200:
            logger.warning("Insufficient data for backtest", symbol=symbol, candles=len(klines))
            return BacktestSummary()

        df = pd.DataFrame(klines)
        logger.info("Historical data loaded", symbol=symbol, candles=len(df))

        # Run backtest
        results = []
        window_size = 200  # Minimum candles needed for analysis
        tracking_hours = self.config.signal_tracking_window_hours
        tracking_candles = int(tracking_hours * 60 / 15)  # Assuming 15m candles

        for i in range(window_size, len(df) - tracking_candles, step_minutes // 15):
            # Slice data up to current point
            current_df = df.iloc[:i].copy()

            # Try to generate signal
            try:
                from binance_bot.analyzer.technical_analysis import (
                    calculate_indicators,
                    check_patterns,
                    calculate_risk_levels,
                    get_higher_tf_trend,
                )

                indicators = calculate_indicators(current_df)
                patterns = check_patterns(current_df)

                # Calculate technical score
                technical_score = self._calculate_quick_score(indicators, patterns)
                if technical_score < 40:
                    continue

                # Determine direction
                direction = self._determine_direction_quick(indicators, patterns)
                if not direction:
                    continue

                # Get risk levels
                risk_levels = calculate_risk_levels(current_df, indicators, direction)

                # Calculate confidence
                confidence = self._calculate_confidence_quick(technical_score, indicators)
                if confidence < 60:
                    continue

                # Simulate execution
                entry_price = risk_levels["entry"]
                stop_loss = risk_levels["stop_loss"]
                take_profit = risk_levels["take_profit"]
                entry_time = pd.to_datetime(current_df["timestamp"].iloc[-1], unit='ms')

                # Look ahead to determine outcome
                future_df = df.iloc[i:i + tracking_candles]
                outcome, exit_price, max_profit_pct, max_loss_pct = self._determine_outcome(
                    direction, entry_price, stop_loss, take_profit, future_df
                )

                exit_time = pd.to_datetime(future_df["timestamp"].iloc[-1], unit='ms') if len(future_df) > 0 else None

                # Calculate P&L
                if outcome == "tp_hit":
                    pnl = ((take_profit - entry_price) / entry_price * 100) if direction == "long" else \
                          ((entry_price - take_profit) / entry_price * 100)
                elif outcome == "sl_hit":
                    pnl = ((stop_loss - entry_price) / entry_price * 100) if direction == "long" else \
                          ((entry_price - stop_loss) / entry_price * 100)
                else:
                    pnl = 0

                result = BacktestResult(
                    symbol=symbol,
                    direction=direction,
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    confidence=confidence,
                    entry_time=entry_time,
                    outcome=outcome,
                    exit_price=exit_price,
                    exit_time=exit_time,
                    pnl_percent=pnl,
                    max_profit_pct=max_profit_pct,
                    max_loss_pct=max_loss_pct,
                )
                results.append(result)

            except Exception as e:
                logger.debug("Error in backtest iteration", index=i, error=str(e))
                continue

        # Calculate summary
        summary = self._calculate_summary(results)
        logger.info(
            "Backtest completed",
            symbol=symbol,
            total_signals=summary.total_signals,
            win_rate=summary.win_rate,
            profit_factor=summary.profit_factor,
        )

        return summary

    def _calculate_quick_score(self, indicators, patterns: Dict) -> float:
        """Quick technical score calculation."""
        score = 50

        if indicators.trend == "uptrend":
            score += 15
        elif indicators.trend == "downtrend":
            score -= 15

        if indicators.macd_trend == "bullish":
            score += 10
        elif indicators.macd_trend == "bearish":
            score -= 10

        if indicators.rsi_signal == "oversold":
            score += 10
        elif indicators.rsi_signal == "overbought":
            score -= 10

        if patterns.get("bullish_engulfing") or patterns.get("hammer"):
            score += 10
        if patterns.get("bearish_engulfing") or patterns.get("shooting_star"):
            score -= 10

        return max(0, min(100, score))

    def _determine_direction_quick(self, indicators, patterns: Dict) -> Optional[str]:
        """Quick direction determination."""
        bullish = 0
        bearish = 0

        if indicators.trend == "uptrend":
            bullish += 2
        elif indicators.trend == "downtrend":
            bearish += 2

        if indicators.macd_trend == "bullish":
            bullish += 1
        elif indicators.macd_trend == "bearish":
            bearish += 1

        if indicators.rsi_signal == "oversold":
            bullish += 1
        elif indicators.rsi_signal == "overbought":
            bearish += 1

        if patterns.get("bullish_engulfing") or patterns.get("hammer"):
            bullish += 2
        if patterns.get("bearish_engulfing") or patterns.get("shooting_star"):
            bearish += 2

        if bullish >= 4 and bullish > bearish + 1:
            return "long"
        elif bearish >= 4 and bearish > bullish + 1:
            return "short"

        return None

    def _calculate_confidence_quick(self, technical_score: float, indicators) -> float:
        """Quick confidence calculation."""
        confidence = technical_score

        if indicators.trend_strength and indicators.trend_strength > 0.7:
            confidence += 10

        return max(0, min(100, confidence))

    def _determine_outcome(
        self,
        direction: str,
        entry: float,
        sl: float,
        tp: float,
        future_df: pd.DataFrame,
    ) -> tuple:
        """Determine if TP or SL was hit in the future candles."""
        if future_df.empty:
            return "neutral", None, 0.0, 0.0

        highs = future_df["high"].values
        lows = future_df["low"].values

        highest = max(highs)
        lowest = min(lows)

        if direction == "long":
            max_profit_pct = ((highest - entry) / entry) * 100
            max_loss_pct = ((lowest - entry) / entry) * 100

            # Check if TP or SL was hit first
            for _, row in future_df.iterrows():
                if row["high"] >= tp:
                    return "tp_hit", tp, max_profit_pct, max_loss_pct
                if row["low"] <= sl:
                    return "sl_hit", sl, max_profit_pct, max_loss_pct
        else:
            max_profit_pct = ((entry - lowest) / entry) * 100
            max_loss_pct = ((entry - highest) / entry) * 100

            for _, row in future_df.iterrows():
                if row["low"] <= tp:
                    return "tp_hit", tp, max_profit_pct, max_loss_pct
                if row["high"] >= sl:
                    return "sl_hit", sl, max_profit_pct, max_loss_pct

        return "neutral", future_df["close"].iloc[-1], max_profit_pct, max_loss_pct

    def _calculate_summary(self, results: List[BacktestResult]) -> BacktestSummary:
        """Calculate summary statistics."""
        summary = BacktestSummary(results=results)

        summary.total_signals = len(results)
        summary.tp_hits = sum(1 for r in results if r.outcome == "tp_hit")
        summary.sl_hits = sum(1 for r in results if r.outcome == "sl_hit")
        summary.neutrals = sum(1 for r in results if r.outcome == "neutral")

        summary.calculate_metrics()

        return summary

    def run_multi_symbol(
        self,
        symbols: List[str],
        days: int = 30,
        timeframe: str = "15m",
    ) -> Dict[str, BacktestSummary]:
        """Run backtest for multiple symbols."""
        results = {}
        for symbol in symbols:
            logger.info("Backtesting symbol", symbol=symbol)
            results[symbol] = self.run(symbol, days, timeframe)
        return results
