"""Outcome labelling: what would have happened to a signal, in R, under a :class:`~shared.position_policy.PositionPolicy`.

One pure function, :func:`label_outcome`, is used by the signal tracker (live signals) and the replay engine, so live
and replay labels mean exactly the same thing. The position policy (partials, break-even, trailing, entry mode, fees) is
the one object the live position manager reads too (``order_executor.position_manager``); the default policy is the
behaviour of experiment E00.

Differences from the live manager, all unavoidable with candles: prices are bar highs/lows instead of 10-second ticks;
ATR is the one measured at signal time; fills are exact at the level (slippage is a cost, not a price change); the
stagnation exit is only modelled when the policy enables it.

Intrabar order is unknowable from OHLC, so ties are resolved CONSERVATIVELY and flagged with ``ambiguous_bar``:
if a stop and a target are both reachable inside one bar, the stop is taken first (a stop evaluated at the level it had
when the bar opened).

Window: bars whose ``open_time`` is >= ``signal_ts`` (the first bar AFTER the signal candle closed) and
< ``signal_ts + horizon``. A bar that opened before ``signal_ts`` never participates. ``bar_ms`` is the length of the bars
passed in (15m by default; 1h for a 1h base timeframe).

Limit entry: a resting order at the signal price fills if the price touches it within ``limit_fill_bars`` bars; the fill
bar only counts for the stop (a target in the same bar is not credited); no touch -> outcome "unfilled" (no trade).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from shared.position_policy import PositionPolicy

if TYPE_CHECKING:  # pandas is only needed by callers that build the frame (signal-tracker, replay)
    import pandas as pd

BAR_MS = 900_000  # 15m


@dataclass
class OutcomeLabel:
    outcome: str  # tp_hit / sl_hit / neutral / unfilled (limit entry that never filled)
    r_multiple: float  # realised R over the whole position, WITHOUT costs
    mfe_r: float  # best excursion in R while the position was open
    mae_r: float  # worst excursion in R while the position was open (<= 0)
    bars_to_outcome: int  # 1-based bar of the exit; for neutral the number of bars in the window
    horizon_hours: int
    ambiguous_bar: bool
    fees_r: float  # cost (fees + slippage) in R (>= 0); net R = r_multiple - fees_r
    # Contract 1.2: did price reach +1R before the stop? True / False (stop first) / None (neither within the horizon).
    # Stored explicitly (mfe_r alone is rounded and cannot tell "before the stop" from "after").
    reach_1r: Optional[bool] = None
    # Executions by type, so net R can be recomputed with another slippage WITHOUT re-running replay:
    # cost_r(slippage) = slippage * taker_notional_r; notional_r = sum(fraction * price) / risk over the fills of that type.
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
    policy: Optional[PositionPolicy] = None,
    bar_ms: int = BAR_MS,
) -> Optional[OutcomeLabel]:
    """Label one signal. Returns None when ``bars_after`` does not cover the whole horizon yet.

    ``bars_after``: candles of ``bar_ms`` with open_time (ms), high, low, close; extra columns are ignored.
    ``fees``: taker fee rate, used only when no ``policy`` is given (the policy carries its own fees and slippage).
    """
    policy = policy or PositionPolicy(taker_fee=fees)
    is_long = direction == "long"
    sign = 1.0 if is_long else -1.0
    risk = abs(entry - sl)
    if risk <= 0 or entry <= 0:
        return None

    start_ms = _to_ms(signal_ts)
    end_ms = start_ms + horizon_hours * 3_600_000
    expected = horizon_hours * 3_600_000 // bar_ms
    window = bars_after[(bars_after["open_time"] >= start_ms) & (bars_after["open_time"] < end_ms)].sort_values("open_time")
    if len(window) < expected or int(window["open_time"].iloc[0]) != start_ms or int(window["open_time"].iloc[-1]) != end_ms - bar_ms:
        return None  # horizon not fully observed yet (or the data has holes at its edges)

    def r_of(price: float) -> float:
        return sign * (price - entry) / risk

    def price_of(r: float) -> float:
        return entry + sign * r * risk

    tp_r = r_of(tp)
    stop = sl
    remaining = 1.0
    realized = 0.0  # R realised by fills
    fills: list[tuple[float, float, str]] = []  # (fraction, price, "taker"|"maker") incl. the entry
    # ascending r; the full TP goes after a partial at the same level (r_of(tp) can be 1.9999999 for a 2R target)
    levels = sorted([(r, f, False) for r, f in policy.partials] + [(tp_r, 0.0, True)], key=lambda t: t[0] + (1e-9 if t[2] else 0.0))
    partial_done = [False] * len(policy.partials)
    first_partial_done = False
    trailing = False
    best = entry  # best price reached (high for long, low for short)
    mfe = 0.0
    mae = 0.0
    ambiguous = False
    reached_1r = False
    outcome = "neutral"
    exit_bar = len(window)
    tp_type = policy.tp_fill_type

    def fill(fraction: float, r: float, kind: str) -> None:
        nonlocal remaining, realized
        realized += fraction * r
        remaining -= fraction
        fills.append((fraction, price_of(r), kind))

    highs = window["high"].to_numpy(dtype=float)
    lows = window["low"].to_numpy(dtype=float)
    closes = window["close"].to_numpy(dtype=float)

    def label_now(final_outcome: str, bars: int) -> OutcomeLabel:
        taker = sum(f * p for f, p, k in fills if k == "taker")
        maker = sum(f * p for f, p, k in fills if k == "maker")
        taker_notional_r = taker / risk
        maker_notional_r = maker / risk
        cost = (policy.taker_fee + policy.slippage) * taker_notional_r + policy.maker_fee * maker_notional_r
        reach = True if reached_1r else (False if final_outcome == "sl_hit" else None)
        return OutcomeLabel(
            outcome=final_outcome,
            r_multiple=round(float(realized), 6),
            mfe_r=round(float(mfe), 6),
            mae_r=round(float(mae), 6),
            bars_to_outcome=bars,
            horizon_hours=horizon_hours,
            ambiguous_bar=ambiguous,
            fees_r=round(float(cost), 6),
            reach_1r=reach,
            taker_fills=sum(1 for _, _, k in fills if k == "taker"),
            maker_fills=sum(1 for _, _, k in fills if k == "maker"),
            taker_notional_r=round(float(taker_notional_r), 6),
            maker_notional_r=round(float(maker_notional_r), 6),
        )

    # ---- entry ----
    start = 0
    if policy.entry_mode == "limit":
        fill_bar = None
        for k in range(min(policy.limit_fill_bars, len(window))):
            if (lows[k] <= entry) if is_long else (highs[k] >= entry):
                fill_bar = k
                break
        if fill_bar is None:
            return OutcomeLabel("unfilled", 0.0, 0.0, 0.0, min(policy.limit_fill_bars, len(window)), horizon_hours, False, 0.0, None)
        fills.append((1.0, entry, "maker"))
        k = fill_bar
        adv = lows[k] if is_long else highs[k]
        mae = min(mae, r_of(adv))
        if (lows[k] <= stop) if is_long else (highs[k] >= stop):  # filled and stopped inside the fill bar
            ambiguous = True
            mae = min(mae, r_of(stop))
            fill(remaining, r_of(stop), "taker")
            return label_now("sl_hit", k + 1)
        start = k + 1
        if start >= len(window):
            fill(remaining, r_of(float(closes[-1])), "taker")
            return label_now("neutral", len(window))
    else:
        fills.append((1.0, entry, "taker"))
    position_start_bar = start  # bars elapsed since the position opened, for the stagnation exit

    # ---- management ----
    for i in range(start, len(window)):
        hi, lo = highs[i], lows[i]
        fav_price, adv_price = (hi, lo) if is_long else (lo, hi)
        stop_hit = (lo <= stop) if is_long else (hi >= stop)
        fav_r = r_of(fav_price)
        pending_targets = fav_r >= tp_r or any(not done and fav_r >= r for (r, _), done in zip(policy.partials, partial_done))

        if stop_hit:
            # Conservative: the stop (as it stood when the bar opened) fires first
            if pending_targets:
                ambiguous = True
            mae = min(mae, r_of(stop))
            fill(remaining, r_of(stop), "taker")
            return label_now("sl_hit", i + 1)

        if fav_r >= 1.0:  # reached +1R in a bar the stop did not take first
            reached_1r = True
        prev_mfe = mfe
        mfe = max(mfe, fav_r)
        mae = min(mae, r_of(adv_price))

        for r, frac, is_tp in levels:
            if fav_r < (tp_r if is_tp else r):
                continue
            if is_tp:
                fill(remaining, tp_r, tp_type)
                mfe = max(prev_mfe, tp_r)  # the position is gone at the TP level
                return label_now("tp_hit", i + 1)
            idx = policy.partials.index((r, frac))
            if partial_done[idx]:
                continue
            fill(min(frac, remaining), r, tp_type)
            partial_done[idx] = True
            if not first_partial_done:
                first_partial_done = True
                if policy.breakeven_after_first_partial:
                    stop = entry
                    # The bar also dipped back to the new stop: the order is unknown, assume it was hit right after the
                    # first partial (nothing beyond it is credited from this bar)
                    if (lo <= stop) if is_long else (hi >= stop):
                        ambiguous = True
                        fill(remaining, 0.0, "taker")
                        return label_now("sl_hit", i + 1)
            if all(partial_done) and policy.trail_after_last_partial and policy.trailing_enabled:
                trailing = True

        # End of bar: advance the best price, activate/tighten the trailing stop for the next bar
        best = max(best, hi) if is_long else min(best, lo)
        if policy.trailing_enabled:
            if r_of(best) >= policy.trail_activation_r:
                trailing = True
            if trailing and atr > 0:
                candidate = best - sign * policy.trail_atr_mult * atr
                if (candidate > stop) if is_long else (candidate < stop):
                    stop = candidate

        # Stagnation exit (live manager rule), only when the policy asks for it
        if policy.stagnation_exit_hours is not None:
            elapsed_hours = (i + 1 - position_start_bar) * bar_ms / 3_600_000
            move_pct = abs(float(closes[i]) - entry) / entry * 100
            if elapsed_hours >= policy.stagnation_exit_hours and move_pct < policy.stagnation_min_move_pct:
                fill(remaining, r_of(float(closes[i])), "taker")
                return label_now("neutral", i + 1)

    fill(remaining, r_of(float(closes[-1])), "taker")
    return label_now("neutral", len(window))
