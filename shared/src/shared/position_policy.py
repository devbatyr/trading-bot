"""PositionPolicy: how a position is managed after entry. ONE definition for labelling and the live position manager.

The defaults reproduce the behaviour of experiment E00 (the platform before phase 3):

* TP1: 50 % of the position closes at +1R, TP2: 30 % at +2R (``partials``); the stop moves to break-even after the first
  partial; the full take-profit of the signal closes whatever is left;
* trailing stop ``1.0 * ATR`` behind the best price, switched on after the last partial or at +1.5R, only ever tightens;
* market entry, every fill is a taker fill (0.05 %).

Experiments change fields through a JSON config (``experiments/*.json``) without touching code. Costs are expressed in R
by :func:`shared.labeling.label_outcome` from the fills it records (see ``OutcomeLabel.taker_notional_r``).
"""

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional


@dataclass
class PositionPolicy:
    # (r, fraction) partial take-profits in ascending r; [] = no partials, the whole position runs to TP or stop
    partials: list[tuple[float, float]] = field(default_factory=lambda: [(1.0, 0.5), (2.0, 0.3)])
    breakeven_after_first_partial: bool = True
    # Trailing stop: enabled only when BOTH are set; None = no trailing at all
    trail_atr_mult: Optional[float] = 1.0
    trail_activation_r: Optional[float] = 1.5
    trail_after_last_partial: bool = True  # trailing also starts once the last partial has been taken
    # Entry: "market" = at the signal price (taker); "limit" = resting order at the signal price, filled if price touches
    # it within limit_fill_bars bars after the signal, otherwise there is no trade (outcome "unfilled")
    entry_mode: str = "market"
    limit_fill_bars: int = 4
    # Fees as a fraction of notional per fill; slippage is charged on taker fills only
    taker_fee: float = 0.0005
    maker_fee: float = 0.0002
    slippage: float = 0.0
    # Whether take-profit exits (partials and the full TP) are resting limit orders (maker) or taker fills.
    # Default taker = E00. Stops, break-even, trailing and stagnation exits are always taker.
    tp_fill_type: str = "taker"
    # Stagnation exit of the live manager: after this many hours, if |close - entry| < min move %, close the rest at market.
    # None = off. The default policy has it OFF, which is what labelling did in E00; the live manager runs with
    # LIVE_STAGNATION_HOURS (see position_manager) - that is the existing difference between labels and live.
    stagnation_exit_hours: Optional[float] = None
    stagnation_min_move_pct: float = 0.3

    def __post_init__(self):
        self.partials = sorted((float(r), float(f)) for r, f in self.partials)
        self.validate()

    def validate(self) -> None:
        if any(r <= 0 or not (0 < f <= 1) for r, f in self.partials) or sum(f for _, f in self.partials) > 1.0 + 1e-9:
            raise ValueError(f"invalid partials {self.partials}")
        if self.entry_mode not in ("market", "limit"):
            raise ValueError("entry_mode must be market or limit")
        if self.tp_fill_type not in ("taker", "maker"):
            raise ValueError("tp_fill_type must be taker or maker")
        if self.limit_fill_bars < 1:
            raise ValueError("limit_fill_bars must be >= 1")
        if min(self.taker_fee, self.maker_fee, self.slippage) < 0:
            raise ValueError("fees and slippage must be >= 0")

    @property
    def trailing_enabled(self) -> bool:
        return self.trail_atr_mult is not None and self.trail_activation_r is not None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["partials"] = [list(p) for p in self.partials]
        return d

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "PositionPolicy":
        known = {f.name for f in fields(cls)}
        unknown = set(data or {}) - known
        if unknown:
            raise ValueError(f"unknown PositionPolicy fields: {sorted(unknown)}")
        return cls(**(data or {}))

    @classmethod
    def from_file(cls, path: str | Path) -> "PositionPolicy":
        return cls.from_dict(json.loads(Path(path).read_text()))
