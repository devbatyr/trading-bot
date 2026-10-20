"""ScannerConfig: every knob of the signal pipeline that experiments change, in one JSON-serialisable object.

The defaults are the behaviour of experiment E00 (the platform before phase 3), so ``ScannerConfig()`` changes nothing.
The live scanner reads a config from ``SCANNER_CONFIG_PATH`` (unset = defaults), replay from ``--config``; the analysis
(``signal_generator.analysis.analyze_frame``), the replay engine, the outcome labelling and the signal tracker all take the
object as a parameter - there are no module-level switches.
"""

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from shared.position_policy import PositionPolicy

TIMEFRAME_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
BARS_PER_DAY = {"15m": 96, "1h": 24, "4h": 6, "1d": 1}
DEFAULT_HIGHER = {"15m": ("1h", "4h"), "1h": ("4h", "1d")}
META_KEYS = {"id", "description", "hypothesis"}  # allowed in experiment files, not part of the behaviour


@dataclass
class ScannerConfig:
    experiment_id: str = "E00"

    # --- stop / target geometry (hypothesis 1) ---
    sl_atr_mult: Optional[float] = None  # None = dynamic VolatilityMetrics.sl_multiplier (1.5 * regime factor)
    sl_atr_timeframe: str = "base"  # "base" | "1h": which ATR the stop distance is measured in
    min_sl_pct: Optional[float] = None  # floor of the stop distance, % of price; None = no floor
    use_order_block_sl: bool = True  # may the stop be moved to an order block (analysis.calculate_adaptive_risk_levels)
    min_risk_reward: Optional[float] = None  # None = regime default (2.0 / 2.5)

    # --- timeframes and horizon (hypothesis 2) ---
    base_timeframe: str = "15m"  # "15m" | "1h"; replay steps by this timeframe
    higher_timeframes: Optional[list[str]] = None  # None = 15m: [1h, 4h]; 1h: [4h, 1d]
    indicator_window_bars: int = 200  # bars of the base timeframe used for indicators / regime / structure
    percentile_window_days: int = 30  # ATR percentile and BTC correlation look-back
    htf1_window_bars: int = 60
    htf2_window_bars: int = 50
    btc_htf_window_bars: int = 100
    horizon_hours: Optional[int] = None  # None = SIGNAL_TRACKING_WINDOW_HOURS (4)
    label_timeframe: Optional[str] = None  # None = base_timeframe: bars the outcome is simulated on

    # --- regime filters (hypothesis 3), decided from information available at as_of only ---
    skip_weekends: bool = False  # Saturday / Sunday UTC of as_of
    one_signal_per_symbol_per_day: bool = False  # UTC day of signal_ts
    min_atr_pct: Optional[float] = None  # base-timeframe ATR(14) as % of price at as_of
    trend_filter_days: Optional[int] = None  # keep a signal only if its direction == sign of the return over the last N CLOSED daily candles

    # --- replay-only control (E05): replace the scanner's direction by a deterministic coin per (symbol, signal_ts) ---
    direction_override: Optional[str] = None  # None | "random" | "trend" (sign of the N-day return, N = trend_filter_days); live refuses it
    direction_seed: int = 0

    position_policy: PositionPolicy = field(default_factory=PositionPolicy)

    def __post_init__(self):
        if isinstance(self.position_policy, dict):
            self.position_policy = PositionPolicy.from_dict(self.position_policy)
        self.validate()

    def validate(self) -> None:
        if self.base_timeframe not in DEFAULT_HIGHER:
            raise ValueError("base_timeframe must be 15m or 1h")
        if self.sl_atr_timeframe not in ("base", "1h"):
            raise ValueError("sl_atr_timeframe must be base or 1h")
        if self.label_timeframe is not None and self.label_timeframe not in ("15m", "1h"):
            raise ValueError("label_timeframe must be 15m or 1h")
        if self.higher_timeframes is not None:
            if len(self.higher_timeframes) != 2 or any(t not in TIMEFRAME_MS for t in self.higher_timeframes):
                raise ValueError("higher_timeframes must be two of 15m/1h/4h/1d")
            if any(TIMEFRAME_MS[t] <= TIMEFRAME_MS[self.base_timeframe] for t in self.higher_timeframes):
                raise ValueError("higher timeframes must be longer than the base timeframe")
        if self.direction_override not in (None, "random", "trend"):
            raise ValueError("direction_override must be null, 'random' or 'trend'")
        if self.direction_override == "trend" and not self.trend_filter_days:
            raise ValueError("direction_override 'trend' needs trend_filter_days")
        if self.trend_filter_days is not None:
            if self.trend_filter_days < 1:
                raise ValueError("trend_filter_days must be >= 1")
            if self.higher[1] != "1d" or self.htf2_window_bars < self.trend_filter_days + 1:
                raise ValueError("trend_filter_days needs 1d as the second higher timeframe and htf2_window_bars >= trend_filter_days + 1")
        for name in ("sl_atr_mult", "min_sl_pct", "min_risk_reward", "min_atr_pct"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.horizon_hours is not None and self.horizon_hours < 1:
            raise ValueError("horizon_hours must be >= 1")

    # ---- derived values ----
    @property
    def higher(self) -> tuple[str, str]:
        return tuple(self.higher_timeframes) if self.higher_timeframes else DEFAULT_HIGHER[self.base_timeframe]  # type: ignore[return-value]

    @property
    def base_ms(self) -> int:
        return TIMEFRAME_MS[self.base_timeframe]

    @property
    def base_window_bars(self) -> int:
        return self.percentile_window_days * BARS_PER_DAY[self.base_timeframe]

    @property
    def label_tf(self) -> str:
        return self.label_timeframe or self.base_timeframe

    @property
    def label_bar_ms(self) -> int:
        return TIMEFRAME_MS[self.label_tf]

    def horizon(self, default_hours: int) -> int:
        return self.horizon_hours or default_hours

    def lookback_days(self, minimum: int = 32) -> int:
        """Days of history before the first step: the longest window (percentile / correlation, or the slower higher frame)."""
        day = TIMEFRAME_MS["1d"]
        htf = max(self.htf1_window_bars * TIMEFRAME_MS[self.higher[0]], self.htf2_window_bars * TIMEFRAME_MS[self.higher[1]],
                  self.btc_htf_window_bars * TIMEFRAME_MS[self.higher[0]])
        return max(minimum, self.percentile_window_days + 2, -(-htf // day) + 2, (self.trend_filter_days or 0) + 3)

    def intervals_needed(self) -> list[str]:
        """Candle intervals replay/live must have for this config (base, the two higher ones, and the label bars)."""
        return sorted({self.base_timeframe, *self.higher, self.label_tf}, key=lambda t: TIMEFRAME_MS[t])

    # ---- (de)serialisation ----
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["position_policy"] = self.position_policy.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "ScannerConfig":
        data = {k: v for k, v in (data or {}).items() if k not in META_KEYS}
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown ScannerConfig fields: {sorted(unknown)}")
        return cls(**data)

    @classmethod
    def from_file(cls, path: str | Path) -> "ScannerConfig":
        data = json.loads(Path(path).read_text())
        cfg = cls.from_dict(data)
        if "experiment_id" not in data and data.get("id"):
            cfg.experiment_id = str(data["id"])
        return cfg


def load_scanner_config(path: Optional[str] = None) -> ScannerConfig:
    """Config from ``path`` or ``SCANNER_CONFIG_PATH``; defaults (E00) when neither is set."""
    path = path or os.environ.get("SCANNER_CONFIG_PATH")
    cfg = ScannerConfig.from_file(path) if path else ScannerConfig()
    if cfg.direction_override is not None:
        raise ValueError("direction_override is a replay-only control and must not be used by live services")
    return cfg
