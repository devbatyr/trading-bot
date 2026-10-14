"""market_regime is a property of the whole scan, so it is asked ONCE per scan_id (single-flight) and reused."""

import asyncio
import time
from typing import Any, Optional

from shared.logger import get_logger

from news_filter.enrichment import NewsContext
from news_filter.nimble_client import NimbleClient, NimbleUnavailable
from news_filter.schema import REGIME_QUESTIONS, derive_regime
from news_filter.state import build_regime_state

logger = get_logger(__name__)


class RegimeProvider:
    def __init__(self, nimble: NimbleClient, ttl_seconds: int = 900):
        self.nimble = nimble
        self.ttl = ttl_seconds
        self._results: dict[str, tuple[float, Optional[dict[str, Any]]]] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self.requests = 0  # Nimble calls made (for tests / observability)

    def _key(self, scan_id: Optional[str]) -> str:
        # Without a scan_id fall back to a 15-minute bucket (one scan interval)
        return scan_id or f"bucket:{int(time.time() // 900)}"

    def _purge(self) -> None:
        now = time.monotonic()
        for key in [k for k, (exp, _) in self._results.items() if exp <= now]:
            del self._results[key]

    async def get(self, scan_id: Optional[str], ctx: NewsContext) -> Optional[dict[str, Any]]:
        """Regime dict or None when unavailable (failures are cached for the scan too: no retry storm)."""
        key = self._key(scan_id)
        self._purge()
        if key in self._results:
            return self._results[key][1]
        if key in self._inflight:
            return await asyncio.shield(self._inflight[key])

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        result: Optional[dict[str, Any]] = None
        try:
            state, _ = build_regime_state(ctx)
            self.requests += 1
            answers, _cached = await self.nimble.ask(state, REGIME_QUESTIONS, cache_scope=f"regime:{key}")
            result = derive_regime(answers.get("market_regime"))
        except NimbleUnavailable as e:
            logger.warning("market_regime unavailable for scan", scan_id=scan_id, reason=e.reason)
        finally:
            self._results[key] = (time.monotonic() + self.ttl, result)
            future.set_result(result)
            self._inflight.pop(key, None)
        return result
