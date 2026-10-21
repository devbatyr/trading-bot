"""Price levels on the exchange tick grid: one rule for analysis, the replay control and the position manager.

Rounding to a fixed number of decimals breaks cheap coins (DOGSUSDT ~0.00004: entry and take-profit collapse into one
number). Levels are snapped to ``tick_size`` instead, with the direction chosen so that rounding never improves the trade:
the stop moves away from the entry, the target moves toward it (R:R never gets better). An unknown tick means NO rounding.
Arithmetic is done in Decimal, so 1e-8 ticks do not pick up float noise.
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Optional

MIN_STOP_TICKS = 2  # a stop closer than this to the entry is not a tradable level


def _ticks(value: float, tick: float, rounding) -> Decimal:
    t = Decimal(str(tick))
    return (Decimal(str(value)) / t).to_integral_value(rounding=rounding) * t


def snap_price(value: float, tick: Optional[float], mode: str = "nearest") -> float:
    """``value`` on the tick grid (``nearest`` | ``down`` | ``up``); unchanged when the tick is unknown."""
    if not tick or tick <= 0:
        return value
    rounding = {"nearest": ROUND_HALF_EVEN, "down": ROUND_FLOOR, "up": ROUND_CEILING}[mode]
    return float(_ticks(value, tick, rounding))


def snap_levels(direction: str, entry: float, stop_loss: float, take_profit: float, tick: Optional[float]) -> Optional[tuple[float, float, float]]:
    """(entry, stop_loss, take_profit) on the tick grid, or None when the rounded trade is degenerate.

    Entry: nearest tick. Long: stop rounds down, target rounds down (toward the entry); short: stop up, target up.
    None: stop or target equal to the entry, a wrong side of the entry, or a stop closer than ``MIN_STOP_TICKS`` ticks.
    """
    long = direction == "long"
    if tick and tick > 0:
        entry = snap_price(entry, tick)
        stop_loss = snap_price(stop_loss, tick, "down" if long else "up")
        take_profit = snap_price(take_profit, tick, "down" if long else "up")
    if stop_loss == entry or take_profit == entry:
        return None
    if not (stop_loss < entry < take_profit if long else take_profit < entry < stop_loss):
        return None
    if tick and tick > 0 and abs(entry - stop_loss) < MIN_STOP_TICKS * tick * (1 - 1e-9):
        return None
    return entry, stop_loss, take_profit
