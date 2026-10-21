"""Replay engine: run the live analysis over history, one 15m step at a time, without look-ahead.

For every step ``as_of`` the engine hands :func:`signal_generator.analysis.analyze_frame` exactly the candles that
had CLOSED by ``as_of`` (``open_time + interval <= as_of``) and the market data known at ``as_of``; whatever the
live scanner would have produced, replay produces. The card is rendered with the single ``render_card`` (no news,
no sentiment: they are not archived) and the outcome is labelled with ``shared.labeling.label_outcome``.
"""

import hashlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Iterator, Optional

import numpy as np
import pandas as pd

from shared.cards.card_v1 import SCHEMA_VERSION, render_card
from shared.labeling import label_outcome
from shared.price import snap_levels
from shared.scanner_config import TIMEFRAME_MS, ScannerConfig
from shared.session_mode import get_auto_mode

from signal_generator.analysis import AnalysisContext, analyze_frame, blocked_by_daily_limit, trend_direction, trend_return

M15_MS = TIMEFRAME_MS["15m"]
H1_MS = TIMEFRAME_MS["1h"]
H4_MS = TIMEFRAME_MS["4h"]
KLINE_COLUMNS = ["open_time", "open", "high", "low", "close", "volume", "quote_volume"]


def _empty_klines() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="int64" if c == "open_time" else "float64") for c in KLINE_COLUMNS})


@dataclass
class SeriesData:
    """Candles of one symbol, ascending, with the lookups the engine needs."""

    symbol: str
    k15: pd.DataFrame = field(default_factory=_empty_klines)
    k1h: pd.DataFrame = field(default_factory=_empty_klines)
    k4h: pd.DataFrame = field(default_factory=_empty_klines)
    funding: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["calc_time", "rate"]))
    oi: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["ts", "open_interest"]))
    k1d: pd.DataFrame = field(default_factory=_empty_klines)

    def __post_init__(self):
        self.frames = {"15m": self.k15, "1h": self.k1h, "4h": self.k4h, "1d": self.k1d}
        self._open = {tf: (df["open_time"].to_numpy() if len(df) else np.array([], dtype="int64")) for tf, df in self.frames.items()}
        self._close = {tf: o + TIMEFRAME_MS[tf] for tf, o in self._open.items()}

    def window(self, interval: str, as_of_ms: int, length: int) -> Optional[pd.DataFrame]:
        """Last ``length`` candles that closed by as_of (a candle closing exactly at as_of is closed)."""
        n = int(np.searchsorted(self._close[interval], as_of_ms, side="right"))
        if n == 0:
            return None
        return self.frames[interval].iloc[max(0, n - length):n]

    def funding_at(self, as_of_ms: int) -> Optional[float]:
        if self.funding.empty:
            return None
        i = int(np.searchsorted(self.funding["calc_time"].to_numpy(), as_of_ms, side="right")) - 1
        return float(self.funding["rate"].iloc[i]) if i >= 0 else None

    def oi_at(self, ts_ms: int, max_age_ms: int = M15_MS) -> Optional[float]:
        """Open interest from the last 5-minute snapshot at or before ts (None if older than max_age)."""
        if self.oi.empty:
            return None
        arr = self.oi["ts"].to_numpy()
        i = int(np.searchsorted(arr, ts_ms, side="right")) - 1
        if i < 0 or ts_ms - int(arr[i]) > max_age_ms:
            return None
        return float(self.oi["open_interest"].iloc[i])

    def bars_after(self, as_of_ms: int, hours: int, interval: str = "15m") -> pd.DataFrame:
        """Candles of ``interval`` opening in [as_of, as_of + horizon)."""
        opens = self._open[interval]
        lo = int(np.searchsorted(opens, as_of_ms, side="left"))
        hi = int(np.searchsorted(opens, as_of_ms + hours * 3_600_000, side="left"))
        return self.frames[interval].iloc[lo:hi]


@dataclass
class ReplaySettings:
    horizon_hours: int = 4  # used when the scanner config does not set its own horizon
    session_gate: bool = True  # skip steps in which the live scanner would be in QUIET mode (by schedule at as_of)
    min_confidence: float = 77.8
    min_confluence: int = 4
    trading_timezone: str = "Asia/Almaty"
    scanner: ScannerConfig = field(default_factory=ScannerConfig)

    def __post_init__(self):
        if isinstance(self.scanner, dict):
            self.scanner = ScannerConfig.from_dict(self.scanner)

    @property
    def horizon(self) -> int:
        return self.scanner.horizon(self.horizon_hours)

    def to_dict(self) -> dict:
        return {
            "horizon_hours": self.horizon_hours, "session_gate": self.session_gate, "min_confidence": self.min_confidence,
            "min_confluence": self.min_confluence, "trading_timezone": self.trading_timezone, "scanner": self.scanner.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ReplaySettings":
        return cls(**data)


@dataclass
class ReplayState:
    """Per-symbol state carried from one chunk (month) to the next."""

    active_until: Optional[datetime] = None  # no new signal before this: the previous one is still open
    last_signal_ts: Optional[datetime] = None  # for the one-signal-per-day rule
    rejects: Optional[dict] = None  # cumulative guard counts of the symbol (price_guard: levels degenerate on the tick grid)

    def to_dict(self) -> dict:
        return {
            "active_until": self.active_until.isoformat() if self.active_until else None,
            "last_signal_ts": self.last_signal_ts.isoformat() if self.last_signal_ts else None,
            "rejects": dict(self.rejects or {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ReplayState":
        def parse(v):
            return datetime.fromisoformat(v) if v else None

        return cls(parse(data.get("active_until")), parse(data.get("last_signal_ts")), dict(data.get("rejects") or {}))


def random_direction(seed: int, symbol: str, signal_ts: datetime) -> str:
    """Deterministic coin per (seed, symbol, signal_ts): independent of worker/shard order."""
    key = f"{seed}|{symbol}|{signal_ts.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"
    return "long" if hashlib.sha256(key.encode()).digest()[0] & 1 == 0 else "short"


def apply_direction_override(result, cfg: ScannerConfig, symbol: str, as_of: datetime, df_1d=None, tick_size: Optional[float] = None):
    """E05 control: keep the signal point, entry, stop and target distances; the direction is a coin flip and the levels are
    mirrored around the entry (same distances, same R:R). The card keeps the scanner's other fields (replay-only, never exported)."""
    if cfg.direction_override is None:
        return result
    if cfg.direction_override == "trend":  # pure momentum at the scanner's signal points; None = no direction -> the point is dropped
        direction = trend_direction(trend_return(df_1d, cfg.trend_filter_days, as_of))
        if direction is None:
            return None
    else:
        direction = random_direction(cfg.direction_seed, symbol, as_of)
    if direction == result.direction:
        return result
    entry = result.entry_price
    levels = snap_levels(direction, entry, 2 * entry - result.stop_loss, 2 * entry - result.take_profit, tick_size)
    if levels is None:
        return None
    _, sl, tp = levels
    card = replace(result.card_inputs, direction=direction, stop_loss=sl, take_profit=tp) if result.card_inputs else None
    return replace(result, direction=direction, stop_loss=sl, take_profit=tp, card_inputs=card)


def iter_steps(start: datetime, end: datetime, step: timedelta = timedelta(minutes=15)) -> Iterator[datetime]:
    """Step boundaries (base-timeframe boundaries) in [start, end]."""
    cur = start
    while cur <= end:
        yield cur
        cur += step


def replay_steps(
    series: SeriesData,
    btc: SeriesData,
    start: datetime,
    end: datetime,
    settings: ReplaySettings,
    tick_size: Optional[float] = None,
    state: Optional[ReplayState] = None,
) -> tuple[list[dict], ReplayState]:
    """Candidates for steps in [start, end] and the state to carry on to the next chunk.

    Dedupe mirrors the live rule "no new signal while one is still active on the symbol": a candidate stays
    active until its outcome (stop/target exit, or the end of the horizon). The optional one-signal-per-day rule
    (``ScannerConfig.one_signal_per_symbol_per_day``) is the same function the live scanner uses.
    """
    cfg = settings.scanner
    state = ReplayState(state.active_until, state.last_signal_ts, dict(state.rejects or {})) if state else ReplayState()
    rejects = Counter(state.rejects)
    out: list[dict] = []
    symbol = series.symbol
    base_tf = cfg.base_timeframe
    htf1, htf2 = cfg.higher
    horizon = settings.horizon
    for as_of in iter_steps(start, end, timedelta(milliseconds=cfg.base_ms)):
        if state.active_until is not None and as_of < state.active_until:
            continue
        if settings.session_gate and get_auto_mode(as_of) != "active":
            continue
        if blocked_by_daily_limit(cfg, state.last_signal_ts, as_of):
            continue
        as_of_ms = int(as_of.timestamp() * 1000)

        w_base = series.window(base_tf, as_of_ms, cfg.base_window_bars)
        if w_base is None or len(w_base) < 50 or int(w_base["open_time"].iloc[-1]) != as_of_ms - cfg.base_ms:
            continue  # no freshly closed candle for this step (gap in the data)

        ctx = AnalysisContext(
            symbol=symbol,
            as_of=as_of,
            funding_rate=series.funding_at(as_of_ms),
            open_interest=series.oi_at(as_of_ms),
            open_interest_4h_ago=series.oi_at(as_of_ms - 4 * 3_600_000),
            liquidations=None,
            df_btc_base=btc.window(base_tf, as_of_ms, cfg.base_window_bars),
            df_btc_htf=btc.window(htf1, as_of_ms, cfg.btc_htf_window_bars),
            tick_size=tick_size,
            rejects=rejects,
            dry_run=True,
            min_confidence=settings.min_confidence,
            min_confluence=settings.min_confluence,
            trading_timezone=settings.trading_timezone,
        )
        result = analyze_frame(
            w_base, series.window(htf1, as_of_ms, cfg.htf1_window_bars), series.window(htf2, as_of_ms, cfg.htf2_window_bars),
            ctx, cfg,
        )
        if result is None:
            continue
        result = apply_direction_override(result, cfg, symbol, as_of, series.window(htf2, as_of_ms, cfg.htf2_window_bars), tick_size)
        if result is None:
            continue

        card_text = render_card(result.card_inputs, None, None)
        label = label_outcome(
            direction=result.direction,
            entry=result.entry_price,
            sl=result.stop_loss,
            tp=result.take_profit,
            atr=float(result.indicators.get("atr") or 0.0),
            bars_after=series.bars_after(as_of_ms, horizon, cfg.label_tf),
            horizon_hours=horizon,
            fees=cfg.position_policy.taker_fee,
            signal_ts=as_of,
            policy=cfg.position_policy,
            bar_ms=cfg.label_bar_ms,
        )
        bars = label.bars_to_outcome if label else horizon * 3_600_000 // cfg.label_bar_ms
        state.active_until = as_of + timedelta(milliseconds=bars * cfg.label_bar_ms)
        state.last_signal_ts = as_of
        out.append({
            "symbol": symbol,
            "direction": result.direction,
            "signal_ts": as_of.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "entry_price": result.entry_price,
            "stop_loss": result.stop_loss,
            "take_profit": result.take_profit,
            "risk_reward_ratio": result.risk_reward_ratio,
            "confidence": result.confidence,
            "technical_score": result.technical_score,
            "card_schema_version": SCHEMA_VERSION,
            "card_inputs": result.card_inputs.to_dict(),
            "card_text": card_text,
            "label": label.to_dict() if label else None,
        })
    state.rejects = dict(rejects)
    return out, state
