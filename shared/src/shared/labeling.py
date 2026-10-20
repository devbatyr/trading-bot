"""Outcome labelling: what would have happened to a signal, in R, under the platform's own position management.

One pure function, :func:`label_outcome`, is used by the signal tracker (live signals) and the replay engine, so live
and replay labels mean exactly the same thing.

Position management mirrors ``order_executor.position_manager.SmartPositionManager`` (its constants live here and the
manager imports them, so the two cannot drift apart):

* TP1: 50 % of the position closes at +1R, the stop moves to break-even (entry).
* TP2: 30 % closes at +2R, the trailing stop is switched on (it is also switched on once +1.5R is reached).
* Trailing stop: ``1.0 * ATR`` behind the best price reached, it only ever tightens.
* The full take-profit (the signal's own TP level) closes whatever is left; the initial/BE/trailing stop closes it too.

Differences from the live manager, all unavoidable with candles: prices are bar highs/lows instead of 10-second
ticks; ATR is the one measured at signal time; fills are exact at the level (no slippage); fees are reported
separately in ``fees_r``.

Intrabar order is unknowable from OHLC, so ties are resolved CONSERVATIVELY and flagged with ``ambiguous_bar``:
if a stop and a target are both reachable inside one bar, the stop is taken first (a stop triggered by the
bar's low/high, evaluated at the level it had when the bar opened).

Window: bars whose ``open_time`` is >= ``signal_ts`` (the first bar AFTER the signal candle closed) and
< ``signal_ts + horizon``. A bar that opened before ``signal_ts`` never participates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pandas is only needed by callers that build the frame (signal-tracker, replay); order-executor imports the constants
    import pandas as pd

TP1_R = 1.0
TP1_FRACTION = 0.5
TP2_R = 2.0
TP2_FRACTION = 0.3
TRAIL_ATR_MULT = 1.0
TRAIL_ACTIVATION_R = 1.5  # trailing starts at +1.5R even before TP2

BAR_MS = 900_000  # 15m


@dataclass
class OutcomeLabel:
    outcome: str  # tp_hit / sl_hit / neutral
    r_multiple: float  # realised R over the whole position, WITHOUT fees
    mfe_r: float  # best excursion in R while the position was open
    mae_r: float  # worst excursion in R while the position was open (<= 0)
    bars_to_outcome: int  # 1-based bar of the exit; for neutral the number of bars in the window
    horizon_hours: int
    ambiguous_bar: bool
    fees_r: float  # cost of fees in R (>= 0); net R = r_multiple - fees_r
    # Contract 1.2: did price reach +1R before the stop? True / False (stop first) / None (neither within the horizon).
    # Stored explicitly (mfe_r alone is rounded and cannot tell "before the stop" from "after").
    reach_1r: Optional[bool] = None
    # Executions by type, so net R can be recomputed with another slippage WITHOUT re-running replay:
    # cost_r(slippage) = slippage * taker_notional_r; taker_notional_r = sum(fraction * price) / risk over taker fills.
    taker_fills: int = 0
    maker_fills: int = 0
    taker_notional_r: float = 0.0
    maker_notional_r: float = 0.0

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _to_ms(ts: datetime) -> int:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return int(ts.timestamp() * 1000)


def label_outcome(
    direction: str,
    entry: float,
    sl: float,
    tp: float,
    atr: float,
    bars_after: pd.DataFrame,
    horizon_hours: int,
    fees: float,
    signal_ts: datetime,
) -> Optional[OutcomeLabel]:
    """Label one signal. Returns None when ``bars_after`` does not cover the whole horizon yet.

    ``bars_after``: 15m candles with open_time (ms), high, low, close; extra columns are ignored.
    ``fees``: taker fee rate per fill (0.0005 = 0.05 %).
    """
    is_long = direction == "long"
    sign = 1.0 if is_long else -1.0
    risk = abs(entry - sl)
    if risk <= 0 or entry <= 0:
        return None

    start_ms = _to_ms(signal_ts)
    end_ms = start_ms + horizon_hours * 3_600_000
    expected = horizon_hours * 3_600_000 // BAR_MS
    window = bars_after[(bars_after["open_time"] >= start_ms) & (bars_after["open_time"] < end_ms)].sort_values("open_time")
    if len(window) < expected or int(window["open_time"].iloc[0]) != start_ms or int(window["open_time"].iloc[-1]) != end_ms - BAR_MS:
        return None  # horizon not fully observed yet (or the data has holes at its edges)

    def r_of(price: float) -> float:
        return sign * (price - entry) / risk

    def price_of(r: float) -> float:
        return entry + sign * r * risk

    tp_r = r_of(tp)
    stop = sl
    remaining = 1.0
    realized = 0.0  # R realised by partial fills
    exits: list[tuple[float, float]] = []  # (fraction, R) per fill, for fees
    tp1_done = tp2_done = trailing = False
    best = entry  # best price reached (high for long, low for short)
    mfe = 0.0
    mae = 0.0
    ambiguous = False
    reached_1r = False
    outcome = "neutral"
    exit_bar = len(window)
    exit_r_remaining: Optional[float] = None

    def fill(fraction: float, r: float) -> None:
        nonlocal remaining, realized
        realized += fraction * r
        remaining -= fraction
        exits.append((fraction, r))

    highs = window["high"].to_numpy(dtype=float)
    lows = window["low"].to_numpy(dtype=float)
    closes = window["close"].to_numpy(dtype=float)

    for i in range(len(window)):
        hi, lo = highs[i], lows[i]
        fav_price, adv_price = (hi, lo) if is_long else (lo, hi)
        stop_hit = (lo <= stop) if is_long else (hi >= stop)

        # Targets reachable in this bar (levels do not depend on what happens inside the bar)
        reach_tp1 = not tp1_done and r_of(fav_price) >= TP1_R
        reach_tp2 = not tp2_done and r_of(fav_price) >= TP2_R
        reach_tp = r_of(fav_price) >= tp_r

        if stop_hit:
            # Conservative: the stop (as it stood when the bar opened) fires first
            if reach_tp1 or reach_tp2 or reach_tp:
                ambiguous = True
            mae = min(mae, r_of(stop))
            exit_r_remaining = r_of(stop)
            fill(remaining, exit_r_remaining)
            outcome = "sl_hit"
            exit_bar = i + 1
            break

        if r_of(fav_price) >= 1.0:  # reached +1R in a bar the stop did not take first
            reached_1r = True
        prev_mfe = mfe
        mfe = max(mfe, r_of(fav_price))
        mae = min(mae, r_of(adv_price))

        done = False
        if reach_tp1:
            fill(TP1_FRACTION, TP1_R)
            tp1_done = True
            stop = entry  # break-even
            # If the bar also dipped back to the new stop we cannot know the order: assume it was hit right after
            # TP1 (nothing beyond TP1 is credited from this bar)
            if (lo <= stop) if is_long else (hi >= stop):
                ambiguous = True
                exit_r_remaining = 0.0
                fill(remaining, 0.0)
                outcome = "sl_hit"
                exit_bar = i + 1
                done = True
        if not done and reach_tp2:
            fill(min(TP2_FRACTION, remaining), TP2_R)
            tp2_done = True
            trailing = True
        if not done and reach_tp:
            exit_r_remaining = tp_r
            fill(remaining, tp_r)
            mfe = max(prev_mfe, tp_r)  # the position is gone at the TP level
            outcome = "tp_hit"
            exit_bar = i + 1
            done = True
        if done:
            break

        # End of bar: advance the best price, activate/tighten the trailing stop for the next bar
        best = max(best, hi) if is_long else min(best, lo)
        if r_of(best) >= TRAIL_ACTIVATION_R:
            trailing = True
        if trailing and atr > 0:
            candidate = best - sign * TRAIL_ATR_MULT * atr
            if (candidate > stop) if is_long else (candidate < stop):
                stop = candidate

    if outcome == "neutral":
        exit_r_remaining = r_of(float(closes[-1]))
        fill(remaining, exit_r_remaining)

    r_multiple = realized
    taker_notional_r = (entry + sum(price_of(r) * frac for frac, r in exits)) / risk  # market entry + every exit
    fees_r = fees * taker_notional_r
    reach_1r = True if reached_1r else (False if outcome == "sl_hit" else None)

    return OutcomeLabel(
        outcome=outcome,
        r_multiple=round(float(r_multiple), 6),
        mfe_r=round(float(mfe), 6),
        mae_r=round(float(mae), 6),
        bars_to_outcome=exit_bar,
        horizon_hours=horizon_hours,
        ambiguous_bar=ambiguous,
        fees_r=round(float(fees_r), 6),
        reach_1r=reach_1r,
        taker_fills=1 + len(exits),
        maker_fills=0,
        taker_notional_r=round(float(taker_notional_r), 6),
        maker_notional_r=0.0,
    )
