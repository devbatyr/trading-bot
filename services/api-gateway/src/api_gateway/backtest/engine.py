"""Comprehensive Backtest Engine for strategy simulation (TASK-5.3).

Simulates multi-factor scanner and Smart Position Management bar-by-bar:
- Strict walk-forward simulation (no lookahead bias).
- Realistic exchange execution with taker/maker fees and slippage.
- Full performance analytics: Win Rate, Profit Factor, Max Drawdown, Sharpe Ratio, Equity Curve.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd
import pandas_ta as ta

from shared.binance_client import BinanceFuturesClient
from shared.logger import get_logger

logger = get_logger(__name__)


@dataclass
class BacktestTradeRecord:
    trade_id: int
    symbol: str
    direction: str
    entry_time: str
    entry_price: float
    exit_time: str
    exit_price: float
    pnl_usd: float
    pnl_pct: float
    exit_reason: str
    fee_paid: float


@dataclass
class BacktestResult:
    symbol: str
    days: int
    initial_balance: float
    final_balance: float
    total_net_pnl_usd: float
    total_return_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    profit_factor: float
    max_drawdown_pct: float
    sharpe_ratio: float
    total_fees_paid: float
    equity_curve: list[dict[str, Any]] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)


class BacktestEngine:
    """Simulates trading strategy on historical Binance Futures candles."""

    def __init__(
        self,
        exchange: Optional[BinanceFuturesClient] = None,
        fee_taker: float = 0.0005,  # 0.05%
        fee_maker: float = 0.0002,  # 0.02%
        slippage: float = 0.0005,   # 0.05%
    ):
        self.exchange = exchange or BinanceFuturesClient()
        self.fee_taker = fee_taker
        self.fee_maker = fee_maker
        self.slippage = slippage

    def run(
        self,
        symbol: str = "BTCUSDT",
        days: int = 30,
        timeframe: str = "15m",
        initial_balance: float = 1000.0,
        risk_per_trade: float = 0.02,
        leverage: int = 5,
        min_confidence: float = 77.8,
    ) -> BacktestResult:
        """Run backtest on historical candles."""
        logger.info(
            "Starting backtest simulation",
            symbol=symbol,
            days=days,
            initial_balance=initial_balance,
        )

        limit = min(days * 24 * 4, 1500)
        klines = self.exchange.get_klines(symbol=symbol, interval=timeframe, limit=limit)
        if not klines or len(klines) < 100:
            logger.warning("Insufficient historical klines for backtest", count=len(klines) if klines else 0)
            return BacktestResult(
                symbol=symbol,
                days=days,
                initial_balance=initial_balance,
                final_balance=initial_balance,
                total_net_pnl_usd=0.0,
                total_return_pct=0.0,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                win_rate_pct=0.0,
                profit_factor=0.0,
                max_drawdown_pct=0.0,
                sharpe_ratio=0.0,
                total_fees_paid=0.0,
            )

        df = pd.DataFrame(klines)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)

        # Technical Indicators calculation
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]

        df["rsi"] = ta.rsi(close, length=14)
        macd = ta.macd(close, fast=12, slow=26, signal=9)
        if macd is not None and not macd.empty:
            df["macd_hist"] = macd[[c for c in macd.columns if "MACDh" in c][0]]
        else:
            df["macd_hist"] = 0.0

        df["ema20"] = ta.ema(close, length=20)
        df["ema50"] = ta.ema(close, length=50)
        df["ema200"] = ta.ema(close, length=200)
        df["atr"] = ta.atr(high, low, close, length=14)
        df["vol_sma"] = ta.sma(volume, length=20)

        balance = initial_balance
        peak_balance = initial_balance
        max_drawdown = 0.0
        trades: list[BacktestTradeRecord] = []
        equity_curve: list[dict[str, Any]] = [
            {"time": str(df["open_time"].iloc[0]), "balance": balance, "drawdown_pct": 0.0}
        ]

        active_trade: Optional[dict[str, Any]] = None
        trade_id_seq = 1

        for i in range(50, len(df)):
            current_bar = df.iloc[i]
            cur_close = current_bar["close"]
            cur_high = current_bar["high"]
            cur_low = current_bar["low"]
            cur_time = str(current_bar.get("open_time", i))

            # 1. Manage currently open trade
            if active_trade is not None:
                is_long = active_trade["direction"] == "long"
                entry_p = active_trade["entry_price"]
                sl_p = active_trade["stop_loss"]
                tp_p = active_trade["take_profit"]
                qty = active_trade["remaining_qty"]
                trade_atr = active_trade["atr"]

                # Update highest/lowest
                if is_long:
                    active_trade["highest_price"] = max(active_trade["highest_price"], cur_high)
                else:
                    active_trade["lowest_price"] = min(active_trade["lowest_price"], cur_low)

                # Check TP1 (R:R 1:1 -> Close 50% and set BE)
                if not active_trade["tp1_hit"]:
                    hit_tp1 = cur_high >= (entry_p + abs(entry_p - sl_p)) if is_long else cur_low <= (entry_p - abs(entry_p - sl_p))
                    if hit_tp1:
                        close_qty = round(active_trade["initial_qty"] * 0.5, 4)
                        pnl_tp1 = (abs(entry_p - sl_p)) * close_qty
                        fee = (cur_close * close_qty) * self.fee_maker
                        active_trade["partial_pnl"] += (pnl_tp1 - fee)
                        active_trade["total_fees"] += fee
                        active_trade["remaining_qty"] -= close_qty
                        active_trade["tp1_hit"] = True
                        active_trade["stop_loss"] = entry_p  # Breakeven

                # Check Dynamic Trailing Stop for runner
                if active_trade["tp1_hit"]:
                    trail_dist = 1.0 * trade_atr
                    if is_long:
                        cand_trail = active_trade["highest_price"] - trail_dist
                        if cand_trail > active_trade["stop_loss"]:
                            active_trade["stop_loss"] = cand_trail
                    else:
                        cand_trail = active_trade["lowest_price"] + trail_dist
                        if cand_trail < active_trade["stop_loss"]:
                            active_trade["stop_loss"] = cand_trail

                # Check Stop Loss / Breakeven trigger
                stopped_out = (cur_low <= active_trade["stop_loss"]) if is_long else (cur_high >= active_trade["stop_loss"])
                take_profit_hit = (cur_high >= tp_p) if is_long else (cur_low <= tp_p)

                if stopped_out or take_profit_hit or (i == len(df) - 1):
                    exit_price = active_trade["stop_loss"] if stopped_out else (tp_p if take_profit_hit else cur_close)
                    exit_reason = "stop_loss" if stopped_out else ("take_profit" if take_profit_hit else "backtest_end")
                    if active_trade["tp1_hit"] and stopped_out:
                        exit_reason = "breakeven_or_trailing_stop"

                    exit_qty = active_trade["remaining_qty"]
                    exit_pnl = ((exit_price - entry_p) if is_long else (entry_p - exit_price)) * exit_qty
                    exit_fee = (exit_price * exit_qty) * self.fee_taker
                    active_trade["total_fees"] += exit_fee

                    total_trade_pnl = active_trade["partial_pnl"] + exit_pnl - exit_fee
                    balance += total_trade_pnl
                    peak_balance = max(peak_balance, balance)
                    dd = ((peak_balance - balance) / peak_balance) * 100.0 if peak_balance > 0 else 0.0
                    max_drawdown = max(max_drawdown, dd)

                    pnl_pct = (total_trade_pnl / (entry_p * active_trade["initial_qty"])) * 100.0 if entry_p > 0 else 0.0

                    trades.append(
                        BacktestTradeRecord(
                            trade_id=active_trade["id"],
                            symbol=symbol,
                            direction=active_trade["direction"],
                            entry_time=active_trade["entry_time"],
                            entry_price=entry_p,
                            exit_time=cur_time,
                            exit_price=round(exit_price, 4),
                            pnl_usd=round(total_trade_pnl, 2),
                            pnl_pct=round(pnl_pct, 2),
                            exit_reason=exit_reason,
                            fee_paid=round(active_trade["total_fees"], 3),
                        )
                    )

                    equity_curve.append({
                        "time": cur_time,
                        "balance": round(balance, 2),
                        "drawdown_pct": round(dd, 2),
                    })
                    active_trade = None
                continue

            # 2. Strategy Signal Detection (Walk-Forward on bar i)
            rsi_val = current_bar["rsi"]
            macd_h = current_bar["macd_hist"]
            ema20 = current_bar["ema20"]
            ema50 = current_bar["ema50"]
            ema200 = current_bar["ema200"]
            vol_val = current_bar["volume"]
            vol_sma = current_bar["vol_sma"]
            bar_atr = current_bar["atr"] or (cur_close * 0.015)

            if pd.isna(rsi_val) or pd.isna(ema200) or bar_atr <= 0:
                continue

            confluences = []
            direction = None

            # Bullish setup check
            if cur_close > ema20 > ema50 and cur_close > ema200:
                confluences.append("EMA bullish alignment")
            if rsi_val > 52.0:
                confluences.append("RSI momentum")
            if macd_h > 0:
                confluences.append("MACD histogram positive")
            if vol_val > 1.2 * vol_sma:
                confluences.append("Volume surge")

            if len(confluences) >= 3 and cur_close > ema50:
                direction = "long"
            elif cur_close < ema20 < ema50 and cur_close < ema200:
                confluences = ["EMA bearish alignment"]
                if rsi_val < 48.0:
                    confluences.append("RSI downward")
                if macd_h < 0:
                    confluences.append("MACD histogram negative")
                if vol_val > 1.2 * vol_sma:
                    confluences.append("Volume surge")
                if len(confluences) >= 3:
                    direction = "short"

            confluence_score = len(confluences) * 16.0 + (10.0 if abs(macd_h) > 0.01 else 0.0)
            confidence = min(95.0, 50.0 + confluence_score)

            # Check confidence cutoff (e.g. 77.8%)
            if direction and confidence >= min_confidence and len(confluences) >= 4:
                # Calculate SL & TP
                sl_distance = bar_atr * 1.5
                if direction == "long":
                    entry_price = cur_close * (1.0 + self.slippage)
                    stop_loss = entry_price - sl_distance
                    take_profit = entry_price + (sl_distance * 2.0)
                else:
                    entry_price = cur_close * (1.0 - self.slippage)
                    stop_loss = entry_price + sl_distance
                    take_profit = entry_price - (sl_distance * 2.0)

                risk_amount = balance * risk_per_trade
                position_qty = risk_amount / abs(entry_price - stop_loss)
                position_qty = round(position_qty, 4)

                if position_qty * entry_price <= balance * leverage:
                    entry_fee = (entry_price * position_qty) * self.fee_taker
                    active_trade = {
                        "id": trade_id_seq,
                        "direction": direction,
                        "entry_time": cur_time,
                        "entry_price": round(entry_price, 4),
                        "stop_loss": round(stop_loss, 4),
                        "take_profit": round(take_profit, 4),
                        "initial_qty": position_qty,
                        "remaining_qty": position_qty,
                        "atr": bar_atr,
                        "tp1_hit": False,
                        "partial_pnl": 0.0,
                        "total_fees": entry_fee,
                        "highest_price": entry_price,
                        "lowest_price": entry_price,
                    }
                    trade_id_seq += 1

        # Summary statistics
        total_trades = len(trades)
        winning_trades = sum(1 for t in trades if t.pnl_usd > 0)
        losing_trades = sum(1 for t in trades if t.pnl_usd < 0)
        win_rate = (winning_trades / total_trades * 100.0) if total_trades > 0 else 0.0

        gross_profit = sum(t.pnl_usd for t in trades if t.pnl_usd > 0)
        gross_loss = abs(sum(t.pnl_usd for t in trades if t.pnl_usd < 0))
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)

        net_pnl = balance - initial_balance
        ret_pct = (net_pnl / initial_balance) * 100.0
        total_fees = sum(t.fee_paid for t in trades)

        # Sharpe ratio (daily return approximation)
        returns = [t.pnl_pct for t in trades]
        if len(returns) > 1 and np.std(returns) > 0:
            sharpe = (np.mean(returns) / np.std(returns)) * math.sqrt(252)
        else:
            sharpe = 0.0

        return BacktestResult(
            symbol=symbol,
            days=days,
            initial_balance=initial_balance,
            final_balance=round(balance, 2),
            total_net_pnl_usd=round(net_pnl, 2),
            total_return_pct=round(ret_pct, 2),
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate_pct=round(win_rate, 1),
            profit_factor=profit_factor,
            max_drawdown_pct=round(max_drawdown, 2),
            sharpe_ratio=round(sharpe, 2),
            total_fees_paid=round(total_fees, 2),
            equity_curve=equity_curve[-100:],  # Last 100 curve points
            trades=[t.__dict__ for t in trades[:50]],  # Recent 50 trades
        )
