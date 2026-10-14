"""Turns one raw signal into ``news_features`` (Nimble) or the "unavailable" fallback."""

import asyncio
import time
from typing import Any, Optional

from shared.config import Config
from shared.logger import get_logger

from news_filter.enrichment import NewsSources
from news_filter.nimble_client import NimbleClient, NimbleUnavailable
from news_filter.regime import RegimeProvider
from news_filter.schema import SCHEMA_VERSION, SYMBOL_QUESTIONS, SchemaError, derive_symbol_features
from news_filter.state import build_symbol_state

logger = get_logger(__name__)

UNAVAILABLE_FEATURES: dict[str, Any] = {"status": "unavailable"}


class NewsFilterService:
    def __init__(self, config: Config, nimble: NimbleClient, sources: NewsSources, regime: RegimeProvider):
        self.config = config
        self.nimble = nimble
        self.sources = sources
        self.regime = regime

    async def score(self, body: dict[str, Any]) -> tuple[dict[str, Any], bool, bool]:
        """Returns (news_features, news_bypassed, news_block). Never raises for Nimble/source problems."""
        symbol = body["symbol"]
        direction = body["direction"]
        started = time.monotonic()

        ctx = await self.sources.gather(symbol)
        state, sources_meta = build_symbol_state(
            symbol, direction, ctx, body,
            funding_threshold=self.config.funding_threshold,
            funding_extreme=self.config.funding_extreme_threshold,
        )

        symbol_task = self.nimble.ask(state, SYMBOL_QUESTIONS, cache_scope=f"sym:{symbol}")
        symbol_result, regime = await asyncio.gather(
            symbol_task, self.regime.get(body.get("scan_id"), ctx), return_exceptions=True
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
        features.update(
            {
                "status": "ok" if regime else "partial",
                "schema_version": SCHEMA_VERSION,
                "model": self.config.nimble_model,
                "direction": direction,
                "market_regime": regime,
                "sources": sources_meta,
                "from_cache": from_cache,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "news_block": news_block,
                "block_threshold": threshold,
            }
        )
        return features, False, news_block
