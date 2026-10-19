"""News sources for the news-filter: CryptoPanic, Binance announcements, Fear & Greed.

Each source is best-effort (a failing source is skipped, never fatal) and cached in Redis. Only items that
carry a publication time inside the last NEWS_WINDOW_HOURS are used.
"""

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import redis.asyncio as aioredis

from shared.config import Config, get_config
from shared.logger import get_logger

logger = get_logger(__name__)

FNG_URL = "https://api.alternative.me/fng/?limit=2"
BINANCE_ANNOUNCEMENTS_URL = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageSize=20&pageNo=1"

NEWS_WINDOW_HOURS = 24
FNG_CACHE_TTL = 6 * 3600  # 6 hours
BINANCE_CACHE_TTL = 3600  # 1 hour
CRYPTOPANIC_CACHE_TTL = 600  # 10 minutes
SOURCE_TIMEOUT = 4.0


@dataclass
class NewsItem:
    title: str
    source: str
    published_at: datetime  # aware UTC
    bullish_votes_pct: Optional[float] = None


@dataclass
class NewsContext:
    """Everything the state builder needs for one symbol."""

    fear_and_greed: Optional[dict[str, Any]] = None
    symbol_news: list[NewsItem] = field(default_factory=list)
    general_news: list[NewsItem] = field(default_factory=list)
    announcements: list[NewsItem] = field(default_factory=list)


def _parse_time(value: Any) -> Optional[datetime]:
    """ISO string or epoch (s / ms) -> aware UTC; None if unusable."""
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000.0 if value > 1e11 else float(value)
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        if isinstance(value, str) and value:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def recent(items: list[NewsItem], now: Optional[datetime] = None, hours: int = NEWS_WINDOW_HOURS) -> list[NewsItem]:
    """Items from the last ``hours`` hours, newest first."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    return sorted((i for i in items if cutoff <= i.published_at <= now + timedelta(minutes=5)), key=lambda i: i.published_at, reverse=True)


def base_asset(symbol: str) -> str:
    symbol = symbol.upper()
    for quote in ("USDT", "BUSD", "USDC"):
        if symbol.endswith(quote):
            return symbol[: -len(quote)]
    return symbol


class NewsSources:
    """Fetches and caches the three news sources."""

    def __init__(self, redis_client: Optional[aioredis.Redis] = None, config: Optional[Config] = None):
        self.redis = redis_client
        self.config = config or get_config()
        self._memory_cache: dict[str, tuple[float, Any]] = {}

    # ---- cache helpers ------------------------------------------------------------------------------------
    async def _cached(self, key: str) -> Optional[Any]:
        if self.redis:
            try:
                raw = await self.redis.get(key)
                if raw:
                    return json.loads(raw)
            except Exception:
                pass
        hit = self._memory_cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        return None

    async def _store(self, key: str, value: Any, ttl: int) -> None:
        self._memory_cache[key] = (time.monotonic() + ttl, value)
        if self.redis:
            try:
                await self.redis.setex(key, ttl, json.dumps(value))
            except Exception:
                pass

    @staticmethod
    def _to_items(raw: list[dict[str, Any]], source: str) -> list[NewsItem]:
        items = []
        for r in raw:
            ts = _parse_time(r.get("ts"))
            if ts and r.get("title"):
                items.append(NewsItem(title=str(r["title"]), source=source, published_at=ts, bullish_votes_pct=r.get("votes_pct")))
        return items

    # ---- sources ------------------------------------------------------------------------------------------
    async def fear_and_greed(self) -> Optional[dict[str, Any]]:
        key = "news:fng"
        cached = await self._cached(key)
        if cached:
            return cached
        try:
            async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
                resp = await client.get(FNG_URL, headers={"User-Agent": "TradingBot/1.0"})
            if resp.status_code == 200:
                data = resp.json().get("data", [{}])
                item = data[0]
                result = {"value": int(item["value"]), "classification": item.get("value_classification", "Neutral"),
                          "yesterday": int(data[1]["value"]) if len(data) > 1 else None}
                await self._store(key, result, FNG_CACHE_TTL)
                return result
        except Exception as e:
            logger.warning("Failed to fetch Fear & Greed index", error=str(e))
        return None

    async def binance_announcements(self) -> list[NewsItem]:
        key = "news:binance_announcements"
        cached = await self._cached(key)
        if cached is None:
            cached = []
            try:
                async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
                    resp = await client.get(BINANCE_ANNOUNCEMENTS_URL, headers={"User-Agent": "TradingBot/1.0"})
                if resp.status_code == 200:
                    for catalog in resp.json().get("data", {}).get("catalogs", []):
                        for art in catalog.get("articles", []):
                            cached.append({"title": art.get("title", ""), "ts": art.get("releaseDate")})
                    await self._store(key, cached, BINANCE_CACHE_TTL)
            except Exception as e:
                logger.warning("Failed to fetch Binance announcements", error=str(e))
        return self._to_items(cached, "binance_announcement")

    async def cryptopanic(self, asset: Optional[str]) -> list[NewsItem]:
        """News for one asset (``asset``) or the general feed (None). Needs CRYPTOPANIC_API_KEY."""
        token = self.config.cryptopanic_api_key
        if not token:
            return []
        key = f"news:cryptopanic:{asset or 'general'}"
        cached = await self._cached(key)
        if cached is None:
            cached = []
            params = {"auth_token": token, "public": "true", "kind": "news"}
            if asset:
                params["currencies"] = asset
            try:
                async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT) as client:
                    resp = await client.get(self.config.cryptopanic_url, params=params)
                if resp.status_code == 200:
                    for r in resp.json().get("results", []):
                        votes = r.get("votes") or {}
                        positive, negative = float(votes.get("positive", 0) or 0), float(votes.get("negative", 0) or 0)
                        cached.append({
                            "title": r.get("title", ""),
                            "ts": r.get("published_at") or r.get("created_at"),
                            "votes_pct": round(positive / (positive + negative) * 100, 1) if positive + negative > 0 else None,
                        })
                    await self._store(key, cached, CRYPTOPANIC_CACHE_TTL)
            except Exception as e:
                logger.warning("Failed to fetch CryptoPanic", asset=asset, error=str(e))
        return self._to_items(cached, "cryptopanic")

    async def gather(self, symbol: str) -> NewsContext:
        """All sources for one symbol, concurrently; failures leave the corresponding part empty."""
        import asyncio

        asset = base_asset(symbol)
        fng, symbol_news, general_news, announcements = await asyncio.gather(
            self.fear_and_greed(),
            self.cryptopanic(asset),
            self.cryptopanic(None),
            self.binance_announcements(),
            return_exceptions=True,
        )

        def ok(value, default):
            return default if isinstance(value, Exception) else value

        return NewsContext(
            fear_and_greed=ok(fng, None),
            symbol_news=ok(symbol_news, []),
            general_news=ok(general_news, []),
            announcements=ok(announcements, []),
        )
