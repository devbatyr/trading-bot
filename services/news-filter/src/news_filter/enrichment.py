"""Market sentiment and news enrichment for trade signals."""

import json
import os
from typing import Any, Optional
import httpx
import redis.asyncio as aioredis

from shared.logger import get_logger

logger = get_logger(__name__)

FNG_URL = "https://api.alternative.me/fng/?limit=1"
BINANCE_ANNOUNCEMENTS_URL = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageSize=20&pageNo=1"

FNG_CACHE_TTL = 6 * 3600  # 6 hours
BINANCE_CACHE_TTL = 3600   # 1 hour


class SentimentEnricher:
    """Enriches trading signals with Fear & Greed index and Binance announcements."""

    def __init__(self, redis_client: Optional[aioredis.Redis] = None) -> None:
        self.redis = redis_client
        self.cryptopanic_token = os.getenv("CRYPTOPANIC_API_KEY", "")
        self._memory_cache: dict[str, Any] = {}

    async def get_fear_and_greed(self) -> dict[str, Any]:
        """Fetch alternative.me Fear & Greed index with 6-hour caching."""
        cache_key = "fng_index_cache"
        if self.redis:
            try:
                cached = await self.redis.get(cache_key)
                if cached:
                    return json.loads(cached)
            except Exception:
                pass

        if cache_key in self._memory_cache:
            return self._memory_cache[cache_key]

        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(FNG_URL, headers={"User-Agent": "TradingBot/1.0"})
                if resp.status_code == 200:
                    data = resp.json()
                    item = data.get("data", [{}])[0]
                    result = {
                        "value": int(item.get("value", 50)),
                        "classification": item.get("value_classification", "Neutral"),
                    }
                    if self.redis:
                        try:
                            await self.redis.setex(cache_key, FNG_CACHE_TTL, json.dumps(result))
                        except Exception:
                            pass
                    self._memory_cache[cache_key] = result
                    return result
        except Exception as e:
            logger.warning("Failed to fetch Fear & Greed index", error=str(e))

        return {"value": 50, "classification": "Neutral"}

    async def get_binance_announcements(self) -> list[str]:
        """Fetch latest Binance announcements (delistings, margin changes)."""
        cache_key = "binance_announcements_cache"
        if self.redis:
            try:
                cached = await self.redis.get(cache_key)
                if cached:
                    return json.loads(cached)
            except Exception:
                pass

        if cache_key in self._memory_cache:
            return self._memory_cache[cache_key]

        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(BINANCE_ANNOUNCEMENTS_URL, headers={"User-Agent": "TradingBot/1.0"})
                if resp.status_code == 200:
                    data = resp.json()
                    titles = []
                    for cat in data.get("data", {}).get("catalogs", []):
                        for art in cat.get("articles", []):
                            title = art.get("title", "")
                            if title:
                                titles.append(title)
                    if self.redis:
                        try:
                            await self.redis.setex(cache_key, BINANCE_CACHE_TTL, json.dumps(titles))
                        except Exception:
                            pass
                    self._memory_cache[cache_key] = titles
                    return titles
        except Exception as e:
            logger.warning("Failed to fetch Binance announcements", error=str(e))

        return []

    async def enrich_signal(self, signal_data: dict[str, Any]) -> dict[str, Any]:
        """Add macro sentiment and delisting warnings to signal data for downstream news features."""
        symbol = signal_data.get("symbol", "").upper()
        base_asset = symbol.replace("USDT", "").replace("BUSD", "")

        # 1. Fear & Greed
        fng = await self.get_fear_and_greed()
        fng_val = fng.get("value", 50)
        fng_class = fng.get("classification", "Neutral")
        sentiment_summary = f"Macro Sentiment: {fng_val}/100 ({fng_class})"

        # 2. Binance Announcements & Delisting Check
        announcements = await self.get_binance_announcements()
        delisting_warning = False
        relevant_titles = []

        delisting_keywords = ["delist", "removal of", "suspend", "close trading"]
        for title in announcements:
            title_lower = title.lower()
            if base_asset.lower() in title_lower:
                relevant_titles.append(title)
                if any(kw in title_lower for kw in delisting_keywords):
                    delisting_warning = True

        if delisting_warning:
            sentiment_summary += f" | ⚠️ ВНИМАНИЕ: Обнаружено объявление о делистинге/снятии пар для {base_asset}!"
            signal_data["delisting_risk"] = True

        signal_data["news_sentiment"] = sentiment_summary
        signal_data["news_titles"] = relevant_titles[:3] if relevant_titles else announcements[:2]

        return signal_data
