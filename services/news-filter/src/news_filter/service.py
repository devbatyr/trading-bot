"""One raw signal -> news snapshot + text card (+ Nimble features in ``decide`` mode)."""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from shared.cards.card_v1 import SCHEMA_VERSION, CardInputs, news_for_card, render_card
from shared.config import Config
from shared.logger import get_logger

from news_filter.enrichment import NewsContext, NewsSources, base_asset
from news_filter.nimble_client import NimbleClient, NimbleUnavailable
from news_filter.regime import RegimeProvider
from news_filter.schema import SCHEMA_VERSION as NIMBLE_SCHEMA_VERSION, SYMBOL_QUESTIONS, SchemaError, derive_symbol_features
from news_filter.state import build_symbol_state

logger = get_logger(__name__)

UNAVAILABLE_FEATURES: dict[str, Any] = {"status": "unavailable"}
NEWS_WINDOW = timedelta(hours=24)


@dataclass
class NewsResult:
    news_features: dict[str, Any]
    news_bypassed: bool
    news_block: bool
    news_snapshot: Optional[dict[str, Any]] = None
    card_text: Optional[str] = None
    card_schema_version: Optional[str] = None


def parse_signal_ts(value: Any) -> datetime:
    """signal_ts from the event (ISO string / datetime) as aware UTC; now() only if the producer sent none."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def build_news_snapshot(ctx: NewsContext, symbol: str, signal_ts: datetime, errors: Optional[list[str]] = None) -> dict[str, Any]:
    """Raw news as fetched, keeping only items published inside (signal_ts - 24h, signal_ts]."""
    asset = base_asset(symbol).lower()
    items = []

    def add(source_items, scope):
        for item in source_items:
            if signal_ts - NEWS_WINDOW <= item.published_at <= signal_ts:
                items.append({
                    "ts": item.published_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "title": item.title, "source": item.source, "scope": scope, "votes_pct": item.bullish_votes_pct,
                })

    add(ctx.symbol_news, "symbol")
    add([a for a in ctx.announcements if asset in a.title.lower()], "announcement")
    add(ctx.general_news, "general")
    fng = ctx.fear_and_greed
    return {
        "signal_ts": signal_ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": items,
        "sentiment": {"value": fng["value"], "classification": fng["classification"], "yesterday": fng.get("yesterday")} if fng else None,
        "errors": errors or [],
    }


class NewsFilterService:
    def __init__(self, config: Config, nimble: Optional[NimbleClient], sources: NewsSources, regime: Optional[RegimeProvider]):
        self.config = config
        self.nimble = nimble
        self.sources = sources
        self.regime = regime

    @property
    def collect_only(self) -> bool:
        return self.config.news_filter_mode != "decide"

    async def process(self, body: dict[str, Any]) -> NewsResult:
        """Collect news, render the card, and (decide mode with Nimble enabled) ask Nimble."""
        symbol = body["symbol"]
        signal_ts = parse_signal_ts(body.get("signal_ts"))
        try:
            ctx = await self.sources.gather(symbol)
        except Exception as e:  # sources are best effort: the card is rendered without news
            logger.warning("news sources failed", symbol=symbol, error=str(e))
            ctx = NewsContext()
        snapshot = build_news_snapshot(ctx, symbol, signal_ts)

        card_text = card_schema = None
        if body.get("card_inputs"):
            news, sentiment = news_for_card(snapshot)
            card_text = render_card(CardInputs.from_dict(body["card_inputs"]), news, sentiment)
            card_schema = SCHEMA_VERSION

        if self.collect_only:
            features = {"status": "collect", "card_schema_version": card_schema,
                        "items": len(snapshot["items"]), "sentiment": bool(snapshot["sentiment"])}
            # Nimble is not consulted: nothing to block on and nothing to shrink the position for.
            return NewsResult(features, True, False, snapshot, card_text, card_schema)

        features, bypassed, block = await self.score(body, ctx)
        return NewsResult(features, bypassed, block, snapshot, card_text, card_schema)

    async def score(self, body: dict[str, Any], ctx: NewsContext) -> tuple[dict[str, Any], bool, bool]:
        """Nimble features: (news_features, news_bypassed, news_block). Never raises for Nimble/source problems."""
        if not self.config.nimble_enabled or self.nimble is None or self.regime is None:
            return dict(UNAVAILABLE_FEATURES), True, False
        symbol = body["symbol"]
        direction = body["direction"]
        started = time.monotonic()

        state, sources_meta = build_symbol_state(
            symbol, direction, ctx, body,
            funding_threshold=self.config.funding_threshold,
            funding_extreme=self.config.funding_extreme_threshold,
            now=parse_signal_ts(body.get("signal_ts")),
        )

        symbol_result, regime = await asyncio.gather(
            self.nimble.ask(state, SYMBOL_QUESTIONS, cache_scope=f"sym:{symbol}"),
            self.regime.get(body.get("scan_id"), ctx),
            return_exceptions=True,
        )
        if isinstance(regime, Exception):
            logger.warning("regime lookup failed", error=str(regime))
            regime = None

        if isinstance(symbol_result, NimbleUnavailable):
            return dict(UNAVAILABLE_FEATURES), True, False
        if isinstance(symbol_result, Exception):
            logger.error("unexpected news scoring error", symbol=symbol, error=str(symbol_result))
            return dict(UNAVAILABLE_FEATURES), True, False

        answers, from_cache = symbol_result
        try:
            features = derive_symbol_features(answers, direction)
        except SchemaError as e:
            logger.warning("Nimble answer unusable, bypassing", symbol=symbol, error=str(e))
            from shared.metrics import NIMBLE_UNAVAILABLE_TOTAL
            NIMBLE_UNAVAILABLE_TOTAL.labels(reason="schema_error").inc()
            return dict(UNAVAILABLE_FEATURES), True, False

        threshold = self.config.news_adverse_block_threshold
        news_block = features["adverse_event_p"] >= threshold
        features.update({
            "status": "ok" if regime else "partial",
            "schema_version": NIMBLE_SCHEMA_VERSION,
            "model": self.config.nimble_model,
            "direction": direction,
            "market_regime": regime,
            "sources": sources_meta,
            "from_cache": from_cache,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "news_block": news_block,
            "block_threshold": threshold,
        })
        return features, False, news_block
