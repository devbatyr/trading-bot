"""card_v1: the text card of a signal (docs/training/dataset-contract.md, section 3).

``render_card`` is the ONLY renderer: the live pipeline, the replay engine and the dataset export all call it.
``CardInputs`` is a plain snapshot of every value the card shows; the card is built ONLY from it (plus the news
and sentiment snapshots), never from live objects, so a card can be re-rendered from the database without
re-running the analysis. All dataclasses are JSON-safe (``to_dict`` / ``from_dict``).

Nothing about the system's decision (approval, selector score, model probabilities, reject reasons) or about the
outcome may enter the card; ``tests/test_card_v1.py`` guards that.
"""

import math
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional
from zoneinfo import ZoneInfo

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


@dataclass
class NewsItemSnapshot:
    ts: str  # ISO-8601 UTC, publication time
    title: str
    source: str  # cryptopanic / binance_announcement
    bullish_votes_pct: Optional[float] = None


@dataclass
class NewsSnapshot:
    """News exactly as fetched for a signal (every item has ts <= signal_ts)."""

    items: list[NewsItemSnapshot] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> Optional["NewsSnapshot"]:
        if not data:
            return None
        return cls(items=[NewsItemSnapshot(**i) for i in data.get("items", [])])


@dataclass
class SentimentSnapshot:
    """Fear & Greed index as of the signal."""

    value: int
    classification: str
    yesterday: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> Optional["SentimentSnapshot"]:
        if not data:
            return None
        return cls(**{k: data.get(k) for k in ("value", "classification", "yesterday")})


# ---- rendering --------------------------------------------------------------------------------------------

NO_NEWS = "No news data available for this period."
MAX_CARD_TOKENS = 2000
# Token estimate: ceil(characters / 4). Deliberately simple and conservative for English text with numbers;
# the model's own tokenizer is not available to this project.
CHARS_PER_TOKEN = 4

# Funding classification used in the card text (absolute value of the rate per 8h)
FUNDING_ELEVATED = 0.0003
FUNDING_EXTREME = 0.001

SOURCE_LABELS = {"cryptopanic": "CryptoPanic", "binance_announcement": "Binance announcements"}
NEGATIVE_KEYWORDS = (
    "hack", "exploit", "drain", "stolen", "breach", "rug pull", "delist", "lawsuit", "sued", "charges",
    "subpoena", "injunction", "halt", "suspend", "insolven", "bankrupt", "depeg", "freeze", "frozen",
)


def approx_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _decimals(tick: Optional[float]) -> Optional[int]:
    if not tick or tick <= 0:
        return None
    exponent = Decimal(str(tick)).normalize().as_tuple().exponent
    return max(0, -exponent)


def fmt_price(value: Optional[float], tick: Optional[float]) -> str:
    """Price with the precision of the symbol's tick size (5 significant digits when the tick is unknown)."""
    if value is None:
        return "n/a"
    places = _decimals(tick)
    if places is not None:
        snapped = round(round(value / tick) * tick, places)
        return f"{snapped:.{places}f}"
    return f"{value:.5g}" if abs(value) < 100_000 else f"{value:.0f}"


def _ordinal(n: float) -> str:
    n = int(round(n))
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _big(value: float) -> str:
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if value >= div:
            scaled = value / div
            return f"{scaled:.0f}{unit}" if scaled >= 100 else f"{scaled:.1f}{unit}"
    return f"{value:.0f}"


def _pct(change: float) -> str:
    return f"{change:+.2f}%"


def _setup(c: CardInputs) -> list[str]:
    sl_pct = (c.stop_loss - c.entry) / c.entry * 100
    tp_pct = (c.take_profit - c.entry) / c.entry * 100
    when = datetime.strptime(c.signal_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(ZoneInfo(c.timezone))
    return [
        f"Symbol: {c.symbol} (USDT-M perpetual). Direction: {c.direction.upper()}. Timeframe: {c.timeframe}.",
        f"Entry {fmt_price(c.entry, c.tick_size)}, stop-loss {fmt_price(c.stop_loss, c.tick_size)} ({_pct(sl_pct)}), "
        f"take-profit {fmt_price(c.take_profit, c.tick_size)} ({_pct(tp_pct)}), risk/reward {c.risk_reward:.1f}.",
        f"Session: {c.session_mode}, {when:%Y-%m-%d %H:%M} {c.timezone} ({when:%A}).",
    ]


def _trend(c: CardInputs) -> list[str]:
    ema = (
        f"EMA 20/50/200 aligned {c.ema_alignment} on {c.timeframe}."
        if c.ema_alignment in ("bullish", "bearish")
        else f"EMA 20/50/200 not aligned on {c.timeframe}."
    )
    adx = f"ADX {c.adx:.0f} ({c.adx_regime})." if c.adx is not None else "ADX not available."
    return [f"{ema} 1h trend: {c.htf_1h}. 4h trend: {c.htf_4h}. {adx}"]


def _momentum(c: CardInputs) -> list[str]:
    if c.rsi is None:
        rsi = "RSI(14) not available."
    elif c.rsi_6_ago is None:
        rsi = f"RSI(14) {c.rsi:.0f}."
    else:
        delta = c.rsi - c.rsi_6_ago
        if delta > 2:
            rsi = f"RSI(14) {c.rsi:.0f}, rising from {c.rsi_6_ago:.0f} over last 6 bars."
        elif delta < -2:
            rsi = f"RSI(14) {c.rsi:.0f}, falling from {c.rsi_6_ago:.0f} over last 6 bars."
        else:
            rsi = f"RSI(14) {c.rsi:.0f}, flat over last 6 bars (was {c.rsi_6_ago:.0f})."
    if c.macd_hist is None:
        macd = "MACD histogram not available."
    else:
        sign = "positive" if c.macd_hist > 0 else "negative" if c.macd_hist < 0 else "zero"
        if c.macd_hist_prev is None:
            macd = f"MACD histogram {sign}."
        else:
            dyn = "expanding" if abs(c.macd_hist) > abs(c.macd_hist_prev) else "contracting"
            macd = f"MACD histogram {sign} and {dyn}."
    stoch = f"Stochastic RSI {c.stoch_rsi:.0f}." if c.stoch_rsi is not None else "Stochastic RSI not available."
    return [f"{rsi} {macd} {stoch}"]


def _volatility(c: CardInputs) -> list[str]:
    if c.atr_pct is None:
        atr = "ATR(14) not available."
    elif c.atr_percentile is None:
        atr = f"ATR(14) {c.atr_pct:.1f}% of price, percentile not available."
    else:
        atr = f"ATR(14) {c.atr_pct:.1f}% of price, {_ordinal(c.atr_percentile)} percentile over {c.atr_percentile_days} days."
    bb = {
        "squeeze": "Bollinger width narrow, squeeze active.",
        "wide": "Bollinger width wide, no squeeze.",
    }.get(c.bb_state, "Bollinger width normal, no squeeze.")
    return [f"{atr} {bb}"]


def _volume(c: CardInputs) -> list[str]:
    vol = f"Volume {c.volume_ratio:.1f}x SMA(20)." if c.volume_ratio is not None else "Volume vs SMA(20) not available."
    qv = f"24h quote volume {_big(c.quote_volume_24h)} USDT." if c.quote_volume_24h is not None else "24h quote volume not available."
    return [f"{vol} OBV {c.obv_trend}. {qv}"]


def _structure(c: CardInputs) -> list[str]:
    tf = c.structure_tf
    if c.bos and c.structure_state == "bullish_bos" and c.swing_high is not None:
        first = f"Break of structure confirmed on {tf} (higher high above {fmt_price(c.swing_high, c.tick_size)})."
    elif c.bos and c.structure_state == "bearish_bos" and c.swing_low is not None:
        first = f"Break of structure confirmed on {tf} (lower low below {fmt_price(c.swing_low, c.tick_size)})."
    elif c.choch and c.structure_state == "bullish_choch" and c.swing_high is not None:
        first = f"Change of character on {tf} (bullish, price above {fmt_price(c.swing_high, c.tick_size)})."
    elif c.choch and c.structure_state == "bearish_choch" and c.swing_low is not None:
        first = f"Change of character on {tf} (bearish, price below {fmt_price(c.swing_low, c.tick_size)})."
    else:
        first = f"No break of structure on {tf} ({c.structure_state.replace('_', ' ')})."
    low = f"Last swing low {fmt_price(c.swing_low, c.tick_size)}." if c.swing_low is not None else "Last swing low not available."
    high = f"Last swing high {fmt_price(c.swing_high, c.tick_size)}." if c.swing_high is not None else "Last swing high not available."
    return [f"{first} {low} {high}"]


def _funding_label(rate: float) -> str:
    magnitude = abs(rate)
    if magnitude < FUNDING_ELEVATED:
        return "neutral"
    level = "extreme" if magnitude >= FUNDING_EXTREME else "elevated"
    return f"{level} {'positive' if rate > 0 else 'negative'}"


def _derivatives(c: CardInputs) -> list[str]:
    funding = (
        f"Funding rate {c.funding_rate * 100:+.3f}% ({_funding_label(c.funding_rate)})."
        if c.funding_rate is not None
        else "Funding rate not available."
    )
    oi = (
        f"Open interest {c.oi_change_4h_pct:+.1f}% over 4h."
        if c.oi_change_4h_pct is not None
        else "Open interest change over 4h not available."
    )
    if c.liq_total_usd is None:
        liq = "Liquidations last 1h: not available."
    elif c.liq_total_usd <= 0 or c.liq_short_share_pct is None:
        liq = "Liquidations last 1h: none."
    else:
        liq = f"Liquidations last 1h: {_big(c.liq_total_usd)} USDT, {c.liq_short_share_pct:.0f}% shorts."
    return [f"{funding} {oi} {liq}"]


def _btc(c: CardInputs) -> list[str]:
    if c.btc_trend_15m is None and c.btc_trend_1h is None and c.btc_corr is None:
        return ["BTC context not available."]
    t15 = c.btc_trend_15m or "not available"
    t1h = c.btc_trend_1h or "not available"
    corr = (
        f"Correlation(30d) with BTC: {c.btc_corr:.2f} ({c.btc_corr_label})."
        if c.btc_corr is not None
        else "Correlation with BTC not available."
    )
    align = {
        "aligned": "BTC direction aligned with signal.",
        "opposed": "BTC direction opposes signal.",
        "neutral": "BTC direction neutral for this signal.",
    }.get(c.btc_alignment or "", "BTC alignment not available.")
    return [f"BTC 15m trend {t15}, 1h {t1h}. {corr} {align}"]


def _score(c: CardInputs) -> list[str]:
    ids = ", ".join(c.confluences) if c.confluences else "none"
    return [f"Technical score {c.technical_score:.1f} of 100. Confluence {len(c.confluences)} of {c.confluence_total}: {ids}."]


def _news_lines(news: Optional[NewsSnapshot]) -> list[str]:
    """One line per item (newest first). Empty list when there is nothing to show."""
    if news is None or not news.items:
        return []
    lines = []
    for item in sorted(news.items, key=lambda i: i.ts, reverse=True):
        ts = datetime.strptime(item.ts[:16], "%Y-%m-%dT%H:%M") if "T" in item.ts else datetime.fromisoformat(item.ts)
        label = SOURCE_LABELS.get(item.source, item.source)
        votes = f", bullish votes {item.bullish_votes_pct:.0f}%" if item.bullish_votes_pct is not None else ""
        lines.append(f"[{ts:%Y-%m-%d %H:%M} UTC] {item.title.strip()} ({label}{votes})")
    return lines


def _negative_line(news: NewsSnapshot) -> str:
    hits = sorted({k for i in news.items for k in NEGATIVE_KEYWORDS if k in i.title.lower()})
    if not hits:
        return "No negative events found."
    return f"Possible negative events in headlines: {', '.join(hits)}."


def _sentiment(regime: Optional[SentimentSnapshot]) -> list[str]:
    if regime is None:
        return [NO_NEWS]
    line = f"Fear & Greed index {regime.value} ({regime.classification})"
    if regime.yesterday is not None:
        line += f", yesterday {regime.yesterday}"
    return [line + "."]


def _assemble(sections: list[tuple[str, list[str]]]) -> str:
    return "\n\n".join("\n".join([title, *body]) for title, body in sections)


def render_card(
    inputs: CardInputs,
    news: Optional[NewsSnapshot] = None,
    regime: Optional[SentimentSnapshot] = None,
) -> str:
    """The card_v1 text. Pure function of its arguments (no clock, no I/O).

    Section order and titles are fixed; an empty section is printed explicitly. If the card exceeds
    MAX_CARD_TOKENS the oldest news lines are dropped first (whole lines only).
    """
    news_lines = _news_lines(news)
    tail = _negative_line(news) if news_lines else None

    def build(lines: list[str]) -> str:
        news_body = [*lines, tail] if lines else [NO_NEWS]
        return _assemble([
            ("SETUP", _setup(inputs)),
            ("TREND", _trend(inputs)),
            ("MOMENTUM", _momentum(inputs)),
            ("VOLATILITY", _volatility(inputs)),
            ("VOLUME", _volume(inputs)),
            ("MARKET STRUCTURE", _structure(inputs)),
            ("DERIVATIVES", _derivatives(inputs)),
            ("BTC CONTEXT", _btc(inputs)),
            ("SCORE", _score(inputs)),
            ("NEWS (last 24h)", news_body),
            ("MARKET SENTIMENT", _sentiment(regime)),
        ])

    text = build(news_lines)
    while approx_tokens(text) > MAX_CARD_TOKENS and news_lines:
        news_lines = news_lines[:-1]  # newest first, so the oldest goes
        text = build(news_lines)
    return text


# ---- news snapshot -> card inputs --------------------------------------------------------------------------
# TradeSignal.news_snapshot is stored as fetched (JSON):
#   {"signal_ts": iso, "items": [{"ts", "title", "source", "scope": symbol|announcement|general, "votes_pct"}],
#    "sentiment": {"value", "classification", "yesterday"} | null, "errors": [...]}
# The card shows a bounded selection of it, chosen by this function so a card can be rebuilt from the stored snapshot.

CARD_NEWS_LIMITS = {"symbol": 6, "announcement": 3, "general": 3}
NEWS_WINDOW_HOURS = 24


def news_for_card(snapshot: Optional[dict[str, Any]]) -> tuple[Optional[NewsSnapshot], Optional[SentimentSnapshot]]:
    if not snapshot:
        return None, None
    signal_ts = datetime.strptime(snapshot["signal_ts"], "%Y-%m-%dT%H:%M:%SZ")
    chosen: list[NewsItemSnapshot] = []
    seen: set[str] = set()
    per_scope: dict[str, int] = {}
    for raw in sorted(snapshot.get("items", []), key=lambda i: i["ts"], reverse=True):
        ts = datetime.strptime(raw["ts"][:19], "%Y-%m-%dT%H:%M:%S")
        age_hours = (signal_ts - ts).total_seconds() / 3600
        if age_hours < 0 or age_hours > NEWS_WINDOW_HOURS:  # nothing newer than the signal, nothing older than 24h
            continue
        scope = raw.get("scope", "general")
        if per_scope.get(scope, 0) >= CARD_NEWS_LIMITS.get(scope, 3) or raw["title"].strip().lower() in seen:
            continue
        per_scope[scope] = per_scope.get(scope, 0) + 1
        seen.add(raw["title"].strip().lower())
        chosen.append(NewsItemSnapshot(ts=raw["ts"], title=raw["title"], source=raw["source"], bullish_votes_pct=raw.get("votes_pct")))
    return (NewsSnapshot(chosen) if chosen else None), SentimentSnapshot.from_dict(snapshot.get("sentiment"))
