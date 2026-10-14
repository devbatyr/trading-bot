"""Builds the plain-text ``state`` the decision model reads (it reads text only).

Layout (highest priority first, lowest priority is trimmed first when the budget is exceeded):
  header (asset, trade direction) / market line (funding, OI) / Fear & Greed / asset news /
  Binance announcements / general crypto news.
News are limited to the last 24 hours (enrichment.recent), newest first.
"""

from datetime import datetime, timezone
from typing import Any, Optional

from news_filter.enrichment import NEWS_WINDOW_HOURS, NewsContext, NewsItem, base_asset, recent

MAX_ITEMS_PER_SOURCE = 8
MAX_TITLE_CHARS = 200
# Hard budget for the state text. The model context is 32K tokens; 24K chars is ~6K tokens, which leaves a wide
# margin for the questions and the answer.
MAX_STATE_CHARS = 24_000


def funding_line(funding_rate: Optional[float], threshold: float, extreme: float) -> Optional[str]:
    if funding_rate is None:
        return None
    pct = funding_rate * 100
    magnitude = abs(funding_rate)
    if magnitude >= extreme:
        label = "EXTREME positive (longs are paying shorts)" if funding_rate > 0 else "EXTREME negative (shorts are paying longs)"
    elif magnitude >= threshold:
        label = "elevated positive" if funding_rate > 0 else "elevated negative"
    else:
        label = "normal"
    return f"Funding rate: {pct:+.4f}% per 8h ({label})"


def _news_lines(title: str, items: list[NewsItem], now: datetime) -> list[str]:
    items = recent(items, now)[:MAX_ITEMS_PER_SOURCE]
    if not items:
        return []
    lines = [f"{title}:"]
    for item in items:
        age_h = max(0.0, (now - item.published_at).total_seconds() / 3600)
        lines.append(f"- [{age_h:.0f}h ago] {item.title.strip()[:MAX_TITLE_CHARS]}")
    return lines


def _fit(sections: list[list[str]]) -> str:
    """Join sections; while over budget drop the last line of the last non-empty section (lowest priority)."""
    sections = [list(s) for s in sections]
    while True:
        text = "\n".join("\n".join(s) for s in sections if s)
        if len(text) <= MAX_STATE_CHARS:
            return text
        for section in reversed(sections[1:] or sections):
            if len(section) > 1:
                section.pop()
                break
        else:
            return text[:MAX_STATE_CHARS]


def build_symbol_state(
    symbol: str,
    direction: str,
    ctx: NewsContext,
    body: dict[str, Any],
    funding_threshold: float,
    funding_extreme: float,
    now: Optional[datetime] = None,
) -> tuple[str, dict[str, Any]]:
    """Returns (state text, sources summary). The trade direction is part of the state (direction_conflict)."""
    now = now or datetime.now(timezone.utc)
    asset = base_asset(symbol)

    header = [f"Asset: {asset} ({symbol}), USDT-margined perpetual futures.", f"Planned trade: {direction.upper()}.",
              f"News window: last {NEWS_WINDOW_HOURS} hours."]
    market: list[str] = []
    f_line = funding_line(body.get("funding_rate"), funding_threshold, funding_extreme)
    if f_line:
        market.append(f_line)
    if body.get("open_interest") is not None:
        market.append(f"Open interest: {float(body['open_interest']):,.0f} contracts")
    fng = []
    if ctx.fear_and_greed:
        fng.append(f"Fear & Greed index: {ctx.fear_and_greed['value']}/100 ({ctx.fear_and_greed['classification']})")

    announcements = [i for i in ctx.announcements if asset.lower() in i.title.lower()]
    other_announcements = [i for i in ctx.announcements if i not in announcements][:3]

    sym_news = _news_lines(f"News about {asset}", ctx.symbol_news, now)
    sym_ann = _news_lines(f"Binance announcements mentioning {asset}", announcements, now)
    gen_ann = _news_lines("Other Binance announcements", other_announcements, now)
    gen_news = _news_lines("General crypto news", ctx.general_news, now)

    text = _fit([header, market, fng, sym_news, sym_ann, gen_news, gen_ann])
    sources = {
        "window_hours": NEWS_WINDOW_HOURS,
        "cryptopanic_symbol": max(len(sym_news) - 1, 0),
        "binance_announcements": max(len(sym_ann) - 1, 0) + max(len(gen_ann) - 1, 0),
        "cryptopanic_general": max(len(gen_news) - 1, 0),
        "fear_greed": bool(ctx.fear_and_greed),
        "funding": bool(f_line),
        "state_chars": len(text),
    }
    return text, sources


def build_regime_state(ctx: NewsContext, now: Optional[datetime] = None) -> tuple[str, dict[str, Any]]:
    """State for the scan-wide market_regime question (no asset, no direction)."""
    now = now or datetime.now(timezone.utc)
    header = ["Overall crypto market (BTC / macro) assessment.", f"News window: last {NEWS_WINDOW_HOURS} hours."]
    fng = []
    if ctx.fear_and_greed:
        fng.append(f"Fear & Greed index: {ctx.fear_and_greed['value']}/100 ({ctx.fear_and_greed['classification']})")
    gen_news = _news_lines("General crypto news", ctx.general_news, now)
    ann = _news_lines("Binance announcements", ctx.announcements[:5], now)
    text = _fit([header, fng, gen_news, ann])
    return text, {"fear_greed": bool(ctx.fear_and_greed), "cryptopanic_general": max(len(gen_news) - 1, 0), "state_chars": len(text)}
