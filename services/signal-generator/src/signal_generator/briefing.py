"""Morning briefing builder — aggregates overnight data into a Telegram report."""

from datetime import datetime, timedelta
from typing import Optional

from shared.database import get_db
from shared.events import MorningBriefingEvent
from shared.logger import get_logger
from shared.models import MarketDataCache

logger = get_logger(__name__)


class MorningBriefingBuilder:
    """Builds morning briefing from overnight market data snapshots."""

    def __init__(self):
        self.now = datetime.utcnow()
        self.cutoff = self.now - timedelta(hours=15)  # 18:00 -> 09:00 = 15h

    def build_briefing(self) -> Optional[MorningBriefingEvent]:
        """Aggregate overnight data and build briefing event."""
        try:
            with get_db() as db:
                snapshots = (
                    db.query(MarketDataCache)
                    .filter(
                        MarketDataCache.is_overnight_snapshot == True,
                        MarketDataCache.cached_at >= self.cutoff,
                    )
                    .all()
                )

                if not snapshots:
                    logger.warning("No overnight snapshots found for briefing")
                    return None

                # Group by symbol
                by_symbol = {}
                for s in snapshots:
                    if s.symbol not in by_symbol:
                        by_symbol[s.symbol] = []
                    by_symbol[s.symbol].append(s)

                # BTC summary
                btc_data = by_symbol.get("BTCUSDT", [])
                btc_open, btc_close, btc_change = self._btc_summary(btc_data)

                # Top movers
                top_movers = self._find_top_movers(by_symbol)

                # Funding spikes
                funding_spikes = self._find_funding_spikes(by_symbol)

                # Liquidations
                total_long, total_short = self._aggregate_liquidations(by_symbol)

                # Market structure notes
                structure_notes = self._build_structure_notes(by_symbol)

                # Potential setups
                potential_setups = self._find_potential_setups(by_symbol)

                return MorningBriefingEvent(
                    btc_price_open=btc_open,
                    btc_price_close=btc_close,
                    btc_change_pct=btc_change,
                    top_movers=top_movers,
                    funding_spikes=funding_spikes,
                    total_long_liquidations=total_long,
                    total_short_liquidations=total_short,
                    structure_notes=structure_notes,
                    potential_setups=potential_setups,
                )

        except Exception as e:
            logger.error("Failed to build morning briefing", error=str(e))
            return None

    def _btc_summary(self, btc_data: list) -> tuple[float, float, float]:
        """Calculate BTC open/close/change from overnight snapshots."""
        if not btc_data:
            return 0.0, 0.0, 0.0

        sorted_data = sorted(btc_data, key=lambda x: x.cached_at)
        open_price = sorted_data[0].price or 0.0
        close_price = sorted_data[-1].price or 0.0

        change_pct = 0.0
        if open_price > 0:
            change_pct = ((close_price - open_price) / open_price) * 100

        return round(open_price, 2), round(close_price, 2), round(change_pct, 2)

    def _find_top_movers(self, by_symbol: dict) -> list[dict]:
        """Find top 3 movers by price change overnight."""
        movers = []
        for symbol, snapshots in by_symbol.items():
            if len(snapshots) < 2:
                continue
            sorted_snapshots = sorted(snapshots, key=lambda x: x.cached_at)
            open_p = sorted_snapshots[0].price or 0.0
            close_p = sorted_snapshots[-1].price or 0.0
            if open_p > 0:
                change_pct = ((close_p - open_p) / open_p) * 100
                volume = sorted_snapshots[-1].volume_24h or 0.0
                movers.append({
                    "symbol": symbol,
                    "price_change_pct": round(change_pct, 2),
                    "volume_24h": round(volume, 2),
                })

        movers.sort(key=lambda x: abs(x["price_change_pct"]), reverse=True)
        return movers[:3]

    def _find_funding_spikes(self, by_symbol: dict) -> list[dict]:
        """Find symbols with extreme funding rates."""
        spikes = []
        for symbol, snapshots in by_symbol.items():
            # Get latest funding rate
            latest = max(snapshots, key=lambda x: x.cached_at)
            if latest.funding_rate is not None:
                annualized = latest.funding_rate * 3 * 365  # ~8h funding * 3 per day
                if abs(annualized) > 0.10:  # >10% annualized = extreme
                    spikes.append({
                        "symbol": symbol,
                        "funding_rate": round(latest.funding_rate, 6),
                        "annualized": round(annualized * 100, 2),
                    })

        spikes.sort(key=lambda x: abs(x["annualized"]), reverse=True)
        return spikes[:5]

    def _aggregate_liquidations(self, by_symbol: dict) -> tuple[float, float]:
        """Aggregate total long and short liquidations."""
        total_long = 0.0
        total_short = 0.0
        for symbol, snapshots in by_symbol.items():
            latest = max(snapshots, key=lambda x: x.cached_at)
            total_long += latest.long_liquidation_4h or 0.0
            total_short += latest.short_liquidation_4h or 0.0
        return round(total_long, 2), round(total_short, 2)

    def _build_structure_notes(self, by_symbol: dict) -> list[str]:
        """Build market structure notes from latest snapshots."""
        notes = []
        # BTC structure
        btc_data = by_symbol.get("BTCUSDT", [])
        if btc_data:
            latest = max(btc_data, key=lambda x: x.cached_at)
            data = latest.data or {}
            structure = data.get("market_structure", "unknown")
            if "bullish" in structure:
                notes.append("BTC: bullish structure (BOS)")
            elif "bearish" in structure:
                notes.append("BTC: bearish structure (BOS)")
            elif "choch" in structure:
                notes.append("BTC: potential reversal (CHOCH)")

        return notes[:3]

    def _find_potential_setups(self, by_symbol: dict) -> list[dict]:
        """Find potential trading setups for today."""
        setups = []
        for symbol, snapshots in by_symbol.items():
            if len(snapshots) < 2:
                continue
            sorted_snapshots = sorted(snapshots, key=lambda x: x.cached_at)
            latest = sorted_snapshots[-1]
            data = latest.data or {}

            structure = data.get("market_structure", "")
            indicators = data.get("indicators", {})
            rsi = indicators.get("rsi", 50)

            # Look for aligned setups
            if "bullish" in structure and rsi < 50:
                setups.append({
                    "symbol": symbol,
                    "direction": "long",
                    "reason": f"bullish structure + RSI {rsi:.1f}",
                })
            elif "bearish" in structure and rsi > 50:
                setups.append({
                    "symbol": symbol,
                    "direction": "short",
                    "reason": f"bearish structure + RSI {rsi:.1f}",
                })

        return setups[:5]
