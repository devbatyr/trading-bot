"""Replay engine: run the live analysis over history, one 15m step at a time, without look-ahead.

For every step ``as_of`` the engine hands :func:`signal_generator.analysis.analyze_frame` exactly the candles that
had CLOSED by ``as_of`` (``open_time + interval <= as_of``) and the market data known at ``as_of``; whatever the
live scanner would have produced, replay produces. The card is rendered with the single ``render_card`` (no news,
no sentiment: they are not archived) and the outcome is labelled with ``shared.labeling.label_outcome``.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterator, Optional

import numpy as np
import pandas as pd

from shared.cards.card_v1 import SCHEMA_VERSION, CardInputs, render_card
from shared.labeling import label_outcome
from shared.session_mode import get_auto_mode

from signal_generator.analysis import (
    WINDOW_1H, WINDOW_4H, WINDOW_15M, WINDOW_BTC_15M, WINDOW_BTC_1H, AnalysisContext, analyze_frame,
)

M15_MS = 900_000
H1_MS = 3_600_000
H4_MS = 14_400_000


@dataclass
class SeriesData:
    """Candles of one symbol, ascending, with the lookups the engine needs."""

    symbol: str
    k15: pd.DataFrame
    k1h: pd.DataFrame
    k4h: pd.DataFrame
    funding: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["calc_time", "rate"]))
    oi: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["ts", "open_interest"]))

    def __post_init__(self):
        self._close15 = (self.k15["open_time"].to_numpy() + M15_MS) if len(self.k15) else np.array([], dtype="int64")
        self._close1h = (self.k1h["open_time"].to_numpy() + H1_MS) if len(self.k1h) else np.array([], dtype="int64")
        self._close4h = (self.k4h["open_time"].to_numpy() + H4_MS) if len(self.k4h) else np.array([], dtype="int64")
        self._open15 = self.k15["open_time"].to_numpy() if len(self.k15) else np.array([], dtype="int64")

    def window(self, interval: str, as_of_ms: int, length: int) -> Optional[pd.DataFrame]:
        """Last ``length`` candles that closed by as_of (a candle closing exactly at as_of is closed)."""
        df, edges = {"15m": (self.k15, self._close15), "1h": (self.k1h, self._close1h), "4h": (self.k4h, self._close4h)}[interval]
        n = int(np.searchsorted(edges, as_of_ms, side="right"))
        if n == 0:
            return None
        return df.iloc[max(0, n - length):n]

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

    def bars_after(self, as_of_ms: int, hours: int) -> pd.DataFrame:
        """15m candles opening in [as_of, as_of + horizon)."""
        lo = int(np.searchsorted(self._open15, as_of_ms, side="left"))
        hi = int(np.searchsorted(self._open15, as_of_ms + hours * 3_600_000, side="left"))
        return self.k15.iloc[lo:hi]


@dataclass
class ReplaySettings:
    horizon_hours: int = 4
    session_gate: bool = True  # skip steps in which the live scanner would be in QUIET mode (by schedule at as_of)
    min_confidence: float = 77.8
    min_confluence: int = 4
    fee_rate: float = 0.0005
    trading_timezone: str = "Asia/Almaty"


def iter_steps(start: datetime, end: datetime) -> Iterator[datetime]:
    """15m boundaries in [start, end]."""
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(minutes=15)


def replay_steps(
    series: SeriesData,
    btc: SeriesData,
    start: datetime,
    end: datetime,
    settings: ReplaySettings,
    tick_size: Optional[float] = None,
    active_until: Optional[datetime] = None,
) -> tuple[list[dict], Optional[datetime]]:
    """Candidates for steps in [start, end] and the dedupe state (``active_until``) to carry on to the next chunk.

    Dedupe mirrors the live rule "no new signal while one is still active on the symbol": a candidate stays
    active until its outcome (stop/target exit, or the end of the horizon).
    """
    out: list[dict] = []
    symbol = series.symbol
    for as_of in iter_steps(start, end):
        if active_until is not None and as_of < active_until:
            continue
        if settings.session_gate and get_auto_mode(as_of) != "active":
            continue
        as_of_ms = int(as_of.timestamp() * 1000)

        w15 = series.window("15m", as_of_ms, WINDOW_15M)
        if w15 is None or len(w15) < 50 or int(w15["open_time"].iloc[-1]) != as_of_ms - M15_MS:
            continue  # no freshly closed candle for this step (gap in the data)

        ctx = AnalysisContext(
            symbol=symbol,
            as_of=as_of,
            funding_rate=series.funding_at(as_of_ms),
            open_interest=series.oi_at(as_of_ms),
            open_interest_4h_ago=series.oi_at(as_of_ms - 4 * 3_600_000),
            liquidations=None,
            df_btc_15m=btc.window("15m", as_of_ms, WINDOW_BTC_15M),
            df_btc_1h=btc.window("1h", as_of_ms, WINDOW_BTC_1H),
            tick_size=tick_size,
            dry_run=True,
            min_confidence=settings.min_confidence,
            min_confluence=settings.min_confluence,
            trading_timezone=settings.trading_timezone,
        )
        result = analyze_frame(
            w15, series.window("1h", as_of_ms, WINDOW_1H), series.window("4h", as_of_ms, WINDOW_4H), ctx
        )
        if result is None:
            continue

        card_text = render_card(result.card_inputs, None, None)
        label = label_outcome(
            direction=result.direction,
            entry=result.entry_price,
            sl=result.stop_loss,
            tp=result.take_profit,
            atr=float(result.indicators.get("atr") or 0.0),
            bars_after=series.bars_after(as_of_ms, settings.horizon_hours),
            horizon_hours=settings.horizon_hours,
            fees=settings.fee_rate,
            signal_ts=as_of,
        )
        bars = label.bars_to_outcome if label else settings.horizon_hours * 4
        active_until = as_of + timedelta(minutes=15 * bars)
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
    return out, active_until
