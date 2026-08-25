"""News analyzer — Google News RSS + VADER sentiment (no AI, free forever).

Flow:
  1. Fetch headlines for a coin from Google News RSS (free, no API key)
  2. Score each headline with VADER (local lexicon, offline)
  3. Aggregate → adjust signal confidence up/down or block on strong negative
"""

import time
from dataclasses import dataclass
from typing import Dict, List, Optional

import feedparser
import httpx
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from binance_bot.core.config import get_config
from binance_bot.core.logger import logger

# Символ → название монеты для поиска в новостях
COIN_NAMES = {
    "BTC": "Bitcoin",
    "ETH": "Ethereum",
    "BNB": "Binance Coin",
    "SOL": "Solana",
    "XRP": "Ripple XRP",
    "ADA": "Cardano",
    "AVAX": "Avalanche",
    "DOT": "Polkadot",
    "MATIC": "Polygon",
    "LINK": "Chainlink",
    "UNI": "Uniswap",
    "LTC": "Litecoin",
    "ATOM": "Cosmos",
    "ETC": "Ethereum Classic",
    "XLM": "Stellar",
    "ALGO": "Algorand",
    "VET": "VeChain",
    "FIL": "Filecoin",
    "THETA": "Theta",
    "EOS": "EOS",
}


# Крипто-специфичные триггерные слова (VADER их не знает)
NEGATIVE_WORDS = [
    "hack", "hacked", "crash", "crashes", "lawsuit", "sue", "sues",
    "ban", "banned", "fraud", "scam", "exploit", "exploited",
    "liquidation", "selloff", "sell-off", "dump", "rug pull", "rugpull",
    "crackdown", "plunge", "plummets", "collapse", "warning", "risk",
    "shutdown", "freeze", "frozen", "stolen", "theft", "losses",
    "delist", "delisted", "halt", "halts", "probe", "investigation",
    "drop", "drops", "fall", "falls", "bearish", "bear market",
    "recession", "fud", "fear",
]
POSITIVE_WORDS = [
    "etf", "approval", "approved", "adoption", "partnership", "upgrade",
    "breakout", "rally", "rallies", "all-time high", "ath", "surge",
    "surges", "soar", "soars", "institutional", "inflows", "bullish",
    "bull market", "record", "milestone", "launch", "mainnet",
    "growth", "gain", "gains", "recovery", "recover", "win", "wins",
    "adoption", "success", "optimism", "positive", "hopium",
]


def _trigger_bonus(text: str) -> float:
    """Бонус/штраф за крипто-триггерные слова в заголовке.

    VADER не знает крипто-сленг — этот словарь его дополняет.
    Возвращает −0.6..+0.6.
    """
    t = text.lower()
    bonus = 0.0
    for w in NEGATIVE_WORDS:
        if w in t:
            bonus -= 0.3
    for w in POSITIVE_WORDS:
        if w in t:
            bonus += 0.3
    return max(-0.6, min(0.6, bonus))


@dataclass
class NewsImpact:
    """Aggregated news impact for a symbol."""
    symbol: str
    total_posts: int
    sentiment: str  # positive / negative / neutral
    avg_compound: float  # средний VADER compound (-1..+1)
    adjustment: float    # -0.25..+0.15 — коррекция confidence
    top_titles: List[str]

    def is_blocking(self) -> bool:
        """True if news is so negative the signal should be cancelled."""
        return self.adjustment <= -0.20


class NewsAnalyzer:
    """Fetches headlines from Google News RSS and scores with VADER."""

    RSS_URL = "https://news.google.com/rss/search"

    # Кэш: symbol → (timestamp, NewsImpact). RSS бесплатен, но не спамим.
    _cache: Dict[str, tuple] = {}

    def __init__(self):
        config = get_config()
        self.enabled = config.news_enabled
        self.client = httpx.Client(timeout=15.0)
        self.vader = SentimentIntensityAnalyzer()

    def _base_currency(self, symbol: str) -> str:
        """BTCUSDT → BTC."""
        return symbol.replace("USDT", "").replace("BUSD", "")

    def _fetch_headlines(self, symbol: str, hours: int = 6) -> List[str]:
        """Fetch recent headlines for a coin from Google News RSS."""
        base = self._base_currency(symbol)
        coin_name = COIN_NAMES.get(base, base)

        # q: "Bitcoin OR BTC", when:6h — только свежие
        query = f'"{coin_name}" when:{hours}h crypto'
        cutoff = time.time() - hours * 3600

        response = self.client.get(
            self.RSS_URL,
            params={
                "q": query,
                "hl": "en-US",
                "gl": "US",
                "ceid": "US:en",
            },
        )
        response.raise_for_status()

        feed = feedparser.parse(response.content)
        titles = []
        for entry in feed.entries[:15]:
            # Отсекаем источник в конце: "Title - CoinDesk"
            title = entry.get("title", "")
            if " - " in title:
                title = title.rsplit(" - ", 1)[0]
            titles.append(title)

        return titles

    def analyze_symbol(self, symbol: str, hours: int = 6) -> Optional[NewsImpact]:
        """Get aggregated news impact for a symbol."""
        if not self.enabled:
            return None

        # Кэш на 10 минут — RSS можно дёргать часто, но не нужно
        now = time.time()
        if symbol in self._cache:
            cached_at, cached = self._cache[symbol]
            if now - cached_at < 600:
                return cached

        try:
            titles = self._fetch_headlines(symbol, hours)

            if not titles:
                impact = NewsImpact(
                    symbol=symbol, total_posts=0, sentiment="neutral",
                    avg_compound=0.0, adjustment=0.0, top_titles=[],
                )
                self._cache[symbol] = (now, impact)
                return impact

            # VADER + крипто-триггеры
            compounds = []
            for title in titles:
                score = self.vader.polarity_scores(title)
                combined = score["compound"] + _trigger_bonus(title)
                compounds.append(max(-1.0, min(1.0, combined)))

            avg = sum(compounds) / len(compounds)

            # Маппинг среднего compound на коррекцию confidence:
            #   ≤ -0.50 → блок сигнала (критичный негатив)
            #   ≤ -0.20 → -10%
            #   ≥ +0.50 → +15%
            #   ≥ +0.20 → +5%
            if avg <= -0.50:
                sentiment = "negative"
                adjustment = -0.25
            elif avg <= -0.20:
                sentiment = "negative"
                adjustment = -0.10
            elif avg >= 0.50:
                sentiment = "positive"
                adjustment = +0.15
            elif avg >= 0.20:
                sentiment = "positive"
                adjustment = +0.05
            else:
                sentiment = "neutral"
                adjustment = 0.0

            # Топ-3 самых «заряженных» заголовка (по модулю compound)
            scored = sorted(
                zip(titles, compounds),
                key=lambda t: abs(t[1]),
                reverse=True,
            )[:3]
            top_titles = [t for t, _ in scored]

            impact = NewsImpact(
                symbol=symbol,
                total_posts=len(titles),
                sentiment=sentiment,
                avg_compound=avg,
                adjustment=adjustment,
                top_titles=top_titles,
            )

            self._cache[symbol] = (now, impact)
            logger.info(
                "News analyzed (RSS+VADER)",
                symbol=symbol,
                headlines=len(titles),
                sentiment=sentiment,
                avg_compound=round(avg, 3),
                adjustment=adjustment,
            )
            return impact

        except httpx.HTTPStatusError as e:
            logger.warning(f"Google News RSS error: {e.response.status_code}")
            return None
        except Exception as e:
            logger.warning(f"News analysis failed for {symbol}: {e}")
            return None


# Global instance
_news_analyzer: Optional[NewsAnalyzer] = None


def get_news_analyzer() -> NewsAnalyzer:
    """Get or create global NewsAnalyzer."""
    global _news_analyzer
    if _news_analyzer is None:
        _news_analyzer = NewsAnalyzer()
    return _news_analyzer
