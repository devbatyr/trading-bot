"""card_v1: serialisable inputs of the text card (rendering is added in the next commit).

``CardInputs`` is a plain snapshot of every value the card shows. The card is built ONLY from it (plus news and
sentiment snapshots), never from live objects, so a card can be re-rendered from the database without re-running
the analysis. All fields are JSON-safe.
"""

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Optional

SCHEMA_VERSION = "card_v1"
CONFLUENCE_TOTAL = 7  # number of independent confirmations the scoring engine checks


@dataclass
class CardInputs:
    # SETUP
    symbol: str
    direction: str  # long / short
    signal_ts: str  # ISO-8601 UTC, boundary of the last closed 15m candle
    entry: float
    stop_loss: float
    take_profit: float
    risk_reward: float
    timeframe: str = "15m"
    tick_size: Optional[float] = None
    session_mode: str = "ACTIVE"  # ACTIVE / QUIET by the session schedule at signal_ts
    timezone: str = "Asia/Almaty"

    # TREND
    ema_alignment: str = "mixed"  # bullish / bearish / mixed (15m EMA 20/50/200)
    htf_1h: str = "neutral"  # bullish / bearish / neutral
    htf_4h: str = "neutral"
    adx: Optional[float] = None
    adx_regime: str = "ranging"  # trending / ranging

    # MOMENTUM
    rsi: Optional[float] = None
    rsi_6_ago: Optional[float] = None
    macd_hist: Optional[float] = None
    macd_hist_prev: Optional[float] = None
    stoch_rsi: Optional[float] = None

    # VOLATILITY
    atr_pct: Optional[float] = None  # ATR(14) as % of price
    atr_percentile: Optional[float] = None
    atr_percentile_days: Optional[int] = None  # window the percentile was computed over
    bb_state: str = "normal"  # squeeze / wide / normal

    # VOLUME
    volume_ratio: Optional[float] = None  # last volume / SMA(20)
    obv_trend: str = "flat"  # rising / falling / flat
    quote_volume_24h: Optional[float] = None

    # MARKET STRUCTURE
    structure_tf: str = "15m"  # timeframe the structure was measured on
    structure_state: str = "ranging"
    bos: bool = False
    choch: bool = False
    swing_high: Optional[float] = None
    swing_low: Optional[float] = None

    # DERIVATIVES (None = not available)
    funding_rate: Optional[float] = None  # fraction, 0.0001 = 0.01%
    oi_change_4h_pct: Optional[float] = None
    liq_total_usd: Optional[float] = None  # last 1h
    liq_short_share_pct: Optional[float] = None

    # BTC CONTEXT
    btc_trend_15m: Optional[str] = None
    btc_trend_1h: Optional[str] = None
    btc_corr: Optional[float] = None  # signed correlation of 15m log returns over ~30 days
    btc_corr_label: Optional[str] = None  # high / medium / low
    btc_alignment: Optional[str] = None  # aligned / opposed / neutral

    # SCORE
    technical_score: float = 0.0
    confluences: list[str] = field(default_factory=list)
    confluence_total: int = CONFLUENCE_TOTAL

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CardInputs":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})
