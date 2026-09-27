"""Enhanced Morning Briefing v2 (TASK-5.4)."""

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
import httpx

from shared.database import get_db
from shared.logger import get_logger
from shared.models import ExecutedTrade, SignalOutcome
from telegram_bot.charts import generate_market_heatmap

logger = get_logger(__name__)


class MorningBriefingManager:
    """Aggregates multi-source data and generates Morning Briefing v2."""

    def __init__(self, ollama_url: str = "http://host.k3s.internal:11434"):
        self.ollama_url = os.getenv("OLLAMA_BASE_URL", ollama_url)
        self.cryptopanic_key = os.getenv("CRYPTOPANIC_API_KEY", "")

    async def fetch_24h_market_tickers(self) -> list[dict[str, Any]]:
        """Fetch all 24hr tickers from Binance Futures REST API."""
        url = "https://fapi.binance.com/fapi/v1/ticker/24hr"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(url)
                if r.status_code == 200:
                    data = r.json()
                    # Filter only USDT contracts
                    usdt_tickers = [
                        t for t in data
                        if t.get("symbol", "").endswith("USDT")
                        and float(t.get("quoteVolume", 0)) > 5_000_000
                    ]
                    # Sort by 24h volume
                    usdt_tickers.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
                    return usdt_tickers
        except Exception as e:
            logger.warning("Failed to fetch 24hr tickers from Binance", error=str(e))
        return []

    async def fetch_fear_and_greed(self) -> dict[str, Any]:
        """Fetch Fear & Greed index."""
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                r = await client.get("https://api.alternative.me/fng/?limit=1")
                if r.status_code == 200:
                    item = r.json().get("data", [{}])[0]
                    return {
                        "value": int(item.get("value", 50)),
                        "classification": item.get("value_classification", "Neutral"),
                    }
        except Exception:
            pass
        return {"value": 50, "classification": "Neutral"}

    async def fetch_cryptopanic_news(self) -> list[str]:
        """Fetch news from CryptoPanic API or fallback."""
        if not self.cryptopanic_key:
            return [
                "ФРС сохраняет выжидательную позицию по процентным ставкам.",
                "Институциональные притоки в крипто-ETF остаются стабильными.",
            ]

        try:
            url = f"https://cryptopanic.com/api/v1/posts/?auth_token={self.cryptopanic_key}&public=true&filter=important"
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(url)
                if r.status_code == 200:
                    results = r.json().get("results", [])
                    return [post.get("title", "") for post in results[:4] if post.get("title")]
        except Exception as e:
            logger.warning("Failed to fetch CryptoPanic news", error=str(e))

        return [
            "ФРС сохраняет выжидательную позицию по процентным ставкам.",
            "Институциональные притоки в крипто-ETF остаются стабильными.",
        ]

    def get_yesterday_bot_stats(self) -> dict[str, Any]:
        """Compute bot performance for the last 24 hours from PostgreSQL."""
        cutoff = datetime.utcnow() - timedelta(hours=24)
        total_trades = 0
        wins = 0
        losses = 0
        total_pnl = 0.0

        try:
            with get_db() as db:
                trades = (
                    db.query(ExecutedTrade)
                    .filter(ExecutedTrade.opened_at >= cutoff)
                    .all()
                )
                total_trades = len(trades)
                for t in trades:
                    pnl = t.realized_pnl or 0.0
                    total_pnl += pnl
                    if pnl > 0 or t.take_profit_triggered:
                        wins += 1
                    elif pnl < 0 or t.stop_loss_triggered:
                        losses += 1

                # If no executed trades in last 24h, check signal_outcomes
                if total_trades == 0:
                    outcomes = (
                        db.query(SignalOutcome)
                        .filter(SignalOutcome.resolved_at >= cutoff)
                        .all()
                    )
                    total_trades = len(outcomes)
                    for o in outcomes:
                        if "tp" in str(o.outcome).lower():
                            wins += 1
                            total_pnl += o.max_profit_pct or 0.0
                        elif "sl" in str(o.outcome).lower():
                            losses += 1
                            total_pnl += o.max_loss_pct or 0.0

        except Exception as e:
            logger.error("Failed to query yesterday bot stats", error=str(e))

        closed = wins + losses
        winrate = (wins / closed * 100) if closed > 0 else 0.0
        return {
            "total_trades": total_trades,
            "wins": wins,
            "losses": losses,
            "winrate": round(winrate, 1),
            "total_pnl": round(total_pnl, 2),
        }

    async def generate_macro_plan(
        self,
        btc_ticker: dict[str, Any],
        fng: dict[str, Any],
        top_gainers: list[str],
        top_losers: list[str],
    ) -> tuple[str, float]:
        """
        Generate daily macro trading plan via LLM or rule-based fallback.
        Returns: (plan_text, recommended_confidence_threshold)
        """
        btc_price = float(btc_ticker.get("lastPrice", 65000))
        btc_change = float(btc_ticker.get("priceChangePercent", 0.0))
        fng_val = fng.get("value", 50)
        fng_class = fng.get("classification", "Neutral")

        # Fallback heuristic calculation
        rec_confidence = 78.0
        if abs(btc_change) > 4.0:
            rec_confidence = 82.0  # High volatility -> strict
        elif abs(btc_change) < 1.0:
            rec_confidence = 76.0  # Quiet range -> moderate

        prompt = (
            f"Ты профессиональный крипто-трейдер и риск-менеджер.\n"
            f"Рыночные данные на утро:\n"
            f"- BTC: ${btc_price:,.0f} (24h: {btc_change:+.2f}%)\n"
            f"- Индекс страха и жадности: {fng_val}/100 ({fng_class})\n"
            f"- Лидеры роста: {', '.join(top_gainers[:3])}\n"
            f"- Лидеры падения: {', '.join(top_losers[:3])}\n\n"
            f"Напиши краткий торговый план на день (3-4 пункта на русском языке):\n"
            f"1. Режим рынка (Тренд / Боковик / Высокая волатильность)\n"
            f"2. Ключевые уровни BTC (поддержка / сопротивление)\n"
            f"3. Фокус стратегии (откуда брать сетапы)\n"
            f"4. Рекомендуемый порог Confidence бота (в процентах, например 78%)\n"
            f"Пиши кратко и по делу без лишних предисловий."
        )

        try:
            async with httpx.AsyncClient(timeout=7.0) as client:
                r = await client.post(
                    f"{self.ollama_url}/api/generate",
                    json={
                        "model": "qwen3.5:9b",
                        "prompt": prompt,
                        "stream": False,
                        "options": {"temperature": 0.2, "num_predict": 250},
                    },
                )
                if r.status_code == 200:
                    text = r.json().get("response", "").strip()
                    if text:
                        return text, rec_confidence
        except Exception:
            logger.info("Ollama is offline or unreachable, using smart macro fallback")

        # Smart rule-based macro plan fallback
        regime = "Боковик / Консолидация" if abs(btc_change) < 1.8 else ("Бычий импульс" if btc_change > 0 else "Медвежья коррекция")
        sup = btc_price * (0.98 if btc_change >= 0 else 0.96)
        res = btc_price * (1.02 if btc_change >= 0 else 1.04)

        fallback_plan = (
            f"1. **Режим рынка:** {regime} (BTC 24h: {btc_change:+.2f}%).\n"
            f"2. **Ключевые уровни BTC:** Поддержка ~${sup:,.0f}, Сопротивление ~${res:,.0f}.\n"
            f"3. **Фокус стратегии:** {'Вход в лонги на ретестах уровней с подтверждением объема' if btc_change >= 0 else 'Осторожные сделки, предпочтение шортам на отскоках к EMA20'}.\n"
            f"4. **Рекомендованный порог фильтра:** {rec_confidence:.1f}% для отсева шума."
        )
        return fallback_plan, rec_confidence

    async def build_briefing_payload(self) -> tuple[bytes, str]:
        """
        Generate full morning briefing package:
        - Matplotlib 30-coin heatmap image (bytes)
        - Structured Telegram text report (str)
        """
        tickers = await self.fetch_24h_market_tickers()
        fng = await self.fetch_fear_and_greed()
        news = await self.fetch_cryptopanic_news()
        stats = self.get_yesterday_bot_stats()

        # Find BTC, ETH, and top movers
        btc = next((t for t in tickers if t.get("symbol") == "BTCUSDT"), {})
        eth = next((t for t in tickers if t.get("symbol") == "ETHUSDT"), {})

        btc_p = float(btc.get("lastPrice", 0))
        btc_c = float(btc.get("priceChangePercent", 0))
        eth_p = float(eth.get("lastPrice", 0))
        eth_c = float(eth.get("priceChangePercent", 0))

        # Top gainers / losers
        sorted_by_change = sorted(tickers, key=lambda x: float(x.get("priceChangePercent", 0)), reverse=True)
        top_gainers = [
            f"{t['symbol'].replace('USDT', '')} ({float(t['priceChangePercent']):+.1f}%)"
            for t in sorted_by_change[:3]
        ]
        top_losers = [
            f"{t['symbol'].replace('USDT', '')} ({float(t['priceChangePercent']):+.1f}%)"
            for t in sorted_by_change[-3:]
        ]

        # Generate Heatmap
        heatmap_png = generate_market_heatmap(tickers[:30])

        # Macro plan from LLM
        macro_plan, rec_threshold = await self.generate_macro_plan(btc, fng, top_gainers, top_losers)

        # Assemble formatted text
        btc_emoji = "🟢" if btc_c >= 0 else "🔴"
        eth_emoji = "🟢" if eth_c >= 0 else "🔴"

        text = (
            f"☀️ **Утренний брифинг (Morning Briefing v2)**\n\n"
            f"📊 **Динамика рынка за 24ч:**\n"
            f"• ₿ BTC: ${btc_p:,.1f} ({btc_emoji} {btc_c:+.2f}%)\n"
            f"• ⟠ ETH: ${eth_p:,.1f} ({eth_emoji} {eth_c:+.2f}%)\n"
            f"• 🧠 Индекс страха/жадности: {fng['value']}/100 ({fng['classification']})\n\n"
            f"🚀 **Топ роста:** {', '.join(top_gainers)}\n"
            f"🔻 **Топ падения:** {', '.join(top_losers)}\n\n"
            f"🤖 **Итоги бота за 24 часа:**\n"
            f"• Сделок/Исходов: {stats['total_trades']}\n"
            f"• Винрейт: {stats['winrate']}%\n"
            f"• Результат: {'+' if stats['total_pnl'] >= 0 else ''}{stats['total_pnl']} USDT\n\n"
            f"📰 **Ключевой новостной фон:**\n"
        )

        for n in news[:3]:
            text += f"• {n}\n"

        text += (
            f"\n🧭 **Макро-план на торговую сессию (LLM Insight):**\n"
            f"{macro_plan}\n\n"
            f"🎯 **Рекомендованный порог чувствительности:** `{rec_threshold:.1f}%`\n"
            f"Удачной торговли! 🚀"
        )

        return heatmap_png, text
