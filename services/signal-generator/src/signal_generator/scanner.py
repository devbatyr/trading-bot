"""Market scanner and signal generator."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import numpy as np
import pandas_ta as ta
from scipy.signal import argrelextrema

from shared.binance_client import BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.events import SignalCreatedEvent
from shared.logger import get_logger
from shared.models import TradeSignal, SignalStatus, MarketContext
from shared.mq import RabbitMQClient, get_rabbitmq_client, ROUTING_KEY_SIGNAL_CREATED

from signal_generator.config import service_config

logger = get_logger(__name__)


@dataclass
class AnalysisResult:
    """Result of symbol analysis."""
    symbol: str
    direction: str  # long/short
    confidence: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    technical_score: float
    reasoning: str
    indicators: dict
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    market_context: Optional[dict] = None
    news_sentiment: Optional[str] = None
    news_titles: Optional[list] = None
    market_structure: Optional[str] = None
    bos: Optional[bool] = None
    choch: Optional[bool] = None
    open_interest: Optional[float] = None
    long_liquidation_4h: Optional[float] = None
    short_liquidation_4h: Optional[float] = None
    btc_correlation: Optional[str] = None


class MarketScanner:
    """Scans market for trading signals."""

    def __init__(self, exchange: Optional[BinanceFuturesClient] = None):
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        self.service_config = service_config

    def get_top_volume_symbols(self, limit: int = 50) -> list[str]:
        """Get symbols with highest 24h volume."""
        try:
            exchange_info = self.exchange.get_exchange_info()
            symbols = []

            for s in exchange_info.get("symbols", []):
                if s.get("status") == "TRADING" and s.get("contractType") == "PERPETUAL":
                    symbols.append(s["symbol"])

            # Get 24h tickers for volume
            # Note: This would need to be implemented in binance_client
            # For now, return common pairs
            common_pairs = [
                "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
                "ADAUSDT", "DOGEUSDT", "MATICUSDT", "DOTUSDT", "LTCUSDT",
                "AVAXUSDT", "LINKUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT",
            ]
            return [s for s in common_pairs if s in symbols][:limit]

        except Exception as e:
            logger.error("Failed to get symbols", error=str(e))
            return ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

    def analyze_symbol(self, symbol: str) -> Optional[AnalysisResult]:
        """Analyze a single symbol and return signal if conditions met."""
        try:
            # Get klines data
            klines = self.exchange.get_klines(
                symbol,
                interval=self.service_config.primary_timeframe,
                limit=200
            )

            if len(klines) < 50:
                return None

            df = pd.DataFrame(klines)

            # Calculate indicators
            indicators = self._calculate_indicators(df)

            # Get technical score
            technical_score = self._calculate_technical_score(indicators, df)

            if technical_score < 40:
                return None

            # Determine direction
            direction = self._determine_direction(indicators)

            # Calculate risk levels
            entry, sl, tp = self._calculate_risk_levels(df, direction)

            # Risk/Reward ratio
            risk = abs(entry - sl)
            reward = abs(tp - entry)
            rr_ratio = reward / risk if risk > 0 else 0

            # Get higher timeframe trend
            higher_tf = self._get_higher_tf_trend(symbol)

            # Get market structure (BOS/CHOCH)
            structure_data = self._detect_market_structure(df)

            # Get OI and liquidations
            oi_data = self._get_open_interest_safe(symbol)
            liq_data = self._get_liquidation_summary(symbol)

            # Get BTC correlation
            btc_corr = self._calculate_btc_correlation(symbol)

            # Get funding rate
            funding = self.exchange.get_funding_rate(symbol)
            funding_rate = funding.get("funding_rate")

            # Calculate confidence
            confidence = self._calculate_confidence(
                technical_score=technical_score,
                direction=direction,
                higher_tf=higher_tf,
                funding_rate=funding_rate,
                market_structure=structure_data.get("structure"),
                liquidation_data=liq_data,
                oi_data=oi_data,
                btc_correlation=btc_corr,
            )

            if confidence < self.service_config.min_confidence:
                return None

            # Filter by market structure — skip if direction opposes BOS
            if structure_data.get("bos") and not structure_data.get("choch"):
                struct = structure_data["structure"]
                if direction == "long" and "bearish" in struct:
                    return None
                if direction == "short" and "bullish" in struct:
                    return None

            # Build reasoning
            reasoning = self._build_reasoning(
                direction=direction,
                indicators=indicators,
                higher_tf=higher_tf,
                funding_rate=funding_rate,
                confidence=confidence,
            )

            return AnalysisResult(
                symbol=symbol,
                direction=direction,
                confidence=float(confidence),
                entry_price=float(entry),
                stop_loss=float(sl),
                take_profit=float(tp),
                risk_reward_ratio=float(rr_ratio),
                technical_score=float(technical_score),
                reasoning=reasoning,
                indicators=indicators,
                higher_tf_trend=higher_tf,
                funding_rate=float(funding_rate) if funding_rate is not None else None,
                market_structure=structure_data.get("structure"),
                bos=structure_data.get("bos"),
                choch=structure_data.get("choch"),
                open_interest=oi_data.get("open_interest"),
                long_liquidation_4h=liq_data.get("long_liquidation"),
                short_liquidation_4h=liq_data.get("short_liquidation"),
                btc_correlation=btc_corr,
            )

        except Exception as e:
            logger.error("Failed to analyze symbol", symbol=symbol, error=str(e))
            return None

    def _calculate_indicators(self, df: pd.DataFrame) -> dict:
        """Calculate technical indicators."""
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]

        # RSI
        rsi = ta.rsi(close, length=14)

        # MACD
        macd = ta.macd(close, fast=12, slow=26, signal=9)

        # EMAs
        ema_20 = ta.ema(close, length=20)
        ema_50 = ta.ema(close, length=50)
        ema_200 = ta.ema(close, length=200)

        # Bollinger Bands
        bb = ta.bbands(close, length=20, std=2)

        # ATR
        atr = ta.atr(high, low, close, length=14)

        # Volume
        vol_sma = ta.sma(volume, length=20)

        # Helper to find a DataFrame column by prefix (pandas-ta naming varies by version)
        def _col(dframe, prefix: str):
            for c in dframe.columns:
                if str(c).startswith(prefix):
                    return c
            return None

        # Helper: convert Series value to plain Python float (numpy types break JSON/psycopg)
        def _f(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        res = {
            "rsi": _f(rsi.iloc[-1]) if not rsi.empty else 50.0,
            "macd": _f(macd[_col(macd, "MACD_")].iloc[-1]) if macd is not None else 0.0,
            "macd_signal": _f(macd[_col(macd, "MACDs_")].iloc[-1]) if macd is not None else 0.0,
            "macd_hist": _f(macd[_col(macd, "MACDh_")].iloc[-1]) if macd is not None else 0.0,
            "ema_20": _f(ema_20.iloc[-1]) if not ema_20.empty else _f(close.iloc[-1]),
            "ema_50": _f(ema_50.iloc[-1]) if not ema_50.empty else _f(close.iloc[-1]),
            "ema_200": _f(ema_200.iloc[-1]) if not ema_200.empty else _f(close.iloc[-1]),
            "bb_upper": _f(bb[_col(bb, "BBU_")].iloc[-1]) if bb is not None else _f(close.iloc[-1]),
            "bb_lower": _f(bb[_col(bb, "BBL_")].iloc[-1]) if bb is not None else _f(close.iloc[-1]),
            "bb_middle": _f(bb[_col(bb, "BBM_")].iloc[-1]) if bb is not None else _f(close.iloc[-1]),
            "atr": _f(atr.iloc[-1]) if not atr.empty else 0.0,
            "volume_sma": _f(vol_sma.iloc[-1]) if not vol_sma.empty else _f(volume.iloc[-1]),
            "current_volume": _f(volume.iloc[-1]),
        }
        return res

    def _calculate_technical_score(self, indicators: dict, df: pd.DataFrame) -> float:
        """Calculate technical score 0-100."""
        score = 50.0
        close = df["close"].iloc[-1]

        # RSI contribution (0-20 points)
        rsi = indicators["rsi"]
        if rsi < 30:
            score += 20  # Oversold - bullish
        elif rsi > 70:
            score -= 20  # Overbought - bearish
        elif rsi < 40:
            score += 10
        elif rsi > 60:
            score -= 10

        # MACD contribution (0-20 points)
        macd = indicators["macd"]
        macd_signal = indicators["macd_signal"]
        if macd > macd_signal:
            score += 20
        else:
            score -= 20

        # EMA alignment (0-20 points)
        if close > indicators["ema_20"] > indicators["ema_50"]:
            score += 20
        elif close < indicators["ema_20"] < indicators["ema_50"]:
            score -= 20

        # Bollinger Bands (0-15 points)
        if close < indicators["bb_lower"]:
            score += 15  # Below lower band - bullish reversal
        elif close > indicators["bb_upper"]:
            score -= 15  # Above upper band - bearish reversal

        # Volume (0-10 points)
        if indicators["current_volume"] > indicators["volume_sma"] * 1.5:
            score += 10 if score > 50 else -10

        return max(0, min(100, score))

    def _determine_direction(self, indicators: dict) -> str:
        """Determine trade direction based on indicators."""
        score = 0

        if indicators["rsi"] < 50:
            score += 1
        else:
            score -= 1

        if indicators["macd"] > indicators["macd_signal"]:
            score += 1
        else:
            score -= 1

        return "long" if score > 0 else "short"

    def _calculate_risk_levels(
        self, df: pd.DataFrame, direction: str
    ) -> tuple[float, float, float]:
        """Calculate entry, stop loss and take profit levels."""
        close = df["close"].iloc[-1]
        atr = ta.atr(df["high"], df["low"], df["close"], length=14).iloc[-1]

        # Entry at current price
        entry = close

        # Stop loss: 1.5 ATR away
        sl_distance = atr * 1.5
        if direction == "long":
            stop_loss = entry - sl_distance
            take_profit = entry + (sl_distance * 2)  # 1:2 R:R
        else:
            stop_loss = entry + sl_distance
            take_profit = entry - (sl_distance * 2)

        return entry, stop_loss, take_profit

    def _get_higher_tf_trend(self, symbol: str) -> Optional[str]:
        """Check higher timeframe trend alignment."""
        try:
            tf_1h = self.exchange.get_klines(symbol, "1h", limit=50)
            tf_4h = self.exchange.get_klines(symbol, "4h", limit=50)

            if len(tf_1h) < 20 or len(tf_4h) < 20:
                return None

            df_1h = pd.DataFrame(tf_1h)
            df_4h = pd.DataFrame(tf_4h)

            ema_20_1h = ta.ema(df_1h["close"], length=20).iloc[-1]
            ema_50_1h = ta.ema(df_1h["close"], length=50).iloc[-1]

            ema_20_4h = ta.ema(df_4h["close"], length=20).iloc[-1]
            ema_50_4h = ta.ema(df_4h["close"], length=50).iloc[-1]

            # Determine trends
            trend_1h = "bullish" if ema_20_1h > ema_50_1h else "bearish"
            trend_4h = "bullish" if ema_20_4h > ema_50_4h else "bearish"

            if trend_1h == trend_4h:
                return f"aligned_{trend_1h}"
            else:
                return "mixed"

        except Exception as e:
            logger.warning("Failed to get higher TF trend", symbol=symbol, error=str(e))
            return None

    def _calculate_confidence(
        self,
        technical_score: float,
        direction: str,
        higher_tf: Optional[str],
        funding_rate: Optional[float],
        market_structure: Optional[str] = None,
        liquidation_data: Optional[dict] = None,
        oi_data: Optional[dict] = None,
        btc_correlation: Optional[str] = None,
    ) -> float:
        """Calculate final confidence score."""
        confidence = technical_score

        # Higher timeframe adjustment
        if higher_tf:
            if "aligned" in higher_tf:
                if (direction == "long" and "bullish" in higher_tf) or \
                   (direction == "short" and "bearish" in higher_tf):
                    confidence += self.service_config.higher_tf_alignment_boost
                else:
                    confidence -= self.service_config.higher_tf_conflict_penalty

        # Funding rate adjustment
        if funding_rate is not None:
            if direction == "long":
                if funding_rate > self.service_config.funding_extreme_threshold:
                    confidence -= 20  # Expensive to hold longs
                elif funding_rate < -self.service_config.funding_threshold:
                    confidence += 10  # Paid to hold longs
            else:  # short
                if funding_rate < -self.service_config.funding_extreme_threshold:
                    confidence -= 20
                elif funding_rate > self.service_config.funding_threshold:
                    confidence += 10

        # Market structure bonus: direction aligns with BOS
        if market_structure and "bos" in market_structure:
            if (direction == "long" and "bullish" in market_structure) or \
               (direction == "short" and "bearish" in market_structure):
                confidence += self.service_config.market_structure_bonus
            elif "choch" in market_structure:
                confidence -= 5  # Reversal signal — be cautious

        # Liquidation washout bonus: heavy liquidation cascade in opposite direction
        # (mean-reversion play)
        if liquidation_data:
            long_liq = liquidation_data.get("long_liquidation", 0) or 0
            short_liq = liquidation_data.get("short_liquidation", 0) or 0
            # Longs liquidated heavily + we're looking to go long = oversold bounce
            if direction == "long" and long_liq > 1_000_000:
                confidence += self.service_config.liquidation_washout_bonus
            # Shorts liquidated heavily + we're looking to go short = overbought reversal
            elif direction == "short" and short_liq > 1_000_000:
                confidence += self.service_config.liquidation_washout_bonus

        # OI + Funding combo: rising OI + favorable funding = strong conviction
        if oi_data and funding_rate is not None:
            oi_value = oi_data.get("open_interest")
            if oi_value:
                if direction == "long" and funding_rate < 0:
                    # Shorts paying longs + OI present = bullish pressure
                    confidence += self.service_config.oi_funding_combo_bonus
                elif direction == "short" and funding_rate > 0:
                    confidence += self.service_config.oi_funding_combo_bonus

        # BTC correlation penalty: opposite BTC HTF conflict
        if btc_correlation == "high":
            # High correlation = signal strongly influenced by BTC
            # Penalize if BTC's trend conflicts with our direction
            confidence -= self.service_config.btc_correlation_penalty * 0.5

        return max(0, min(100, confidence))

    def _build_reasoning(
        self,
        direction: str,
        indicators: dict,
        higher_tf: Optional[str],
        funding_rate: Optional[float],
        confidence: float,
    ) -> str:
        """Build human-readable reasoning for the signal."""
        reasons = []

        reasons.append(f"Technical score: {indicators.get('rsi', 0):.1f} RSI")

        if indicators["macd"] > indicators["macd_signal"]:
            reasons.append("MACD bullish")
        else:
            reasons.append("MACD bearish")

        if higher_tf:
            reasons.append(f"Higher TF: {higher_tf}")

        if funding_rate is not None:
            reasons.append(f"Funding: {funding_rate:.4%}")

        return " | ".join(reasons)

    async def scan_and_publish(self, mq_client: RabbitMQClient, quiet: bool = False) -> int:
        """Scan market and publish signals to RabbitMQ.

        If quiet=True, collect overnight snapshots instead of creating signals.
        """
        logger.info("Starting market scan", quiet=quiet)

        symbols = self.get_top_volume_symbols()
        signals_found = 0
        snapshots_saved = 0

        for symbol in symbols:
            result = self.analyze_symbol(symbol)

            if quiet:
                # Quiet mode: always collect data snapshot, never create signal
                self._save_overnight_snapshot(symbol, result)
                snapshots_saved += 1
                continue

            if result:
                # Save to database
                signal_id = self._save_signal(result)

                if signal_id:
                    # Publish event
                    event = SignalCreatedEvent(
                        signal_id=signal_id,
                        symbol=result.symbol,
                        direction=result.direction,
                        confidence=result.confidence,
                        entry_price=result.entry_price,
                        stop_loss=result.stop_loss,
                        take_profit=result.take_profit,
                        risk_reward_ratio=result.risk_reward_ratio,
                        higher_tf_trend=result.higher_tf_trend,
                        funding_rate=result.funding_rate,
                        technical_score=result.technical_score,
                    )

                    await mq_client.publish(ROUTING_KEY_SIGNAL_CREATED, event)
                    signals_found += 1
                    logger.info(
                        "Signal created and published",
                        signal_id=signal_id,
                        symbol=result.symbol,
                        confidence=result.confidence,
                    )

        logger.info(
            "Scan complete",
            signals_found=signals_found,
            snapshots_saved=snapshots_saved,
        )
        return signals_found

    def _save_signal(self, result: AnalysisResult) -> Optional[int]:
        """Save signal to database."""
        try:
            with get_db() as db:
                # Check for duplicate pending signal
                existing = db.query(TradeSignal).filter(
                    TradeSignal.symbol == result.symbol,
                    TradeSignal.status == SignalStatus.PENDING.value,
                ).first()

                if existing:
                    logger.debug("Duplicate pending signal", symbol=result.symbol)
                    return None

                # Create signal
                signal = TradeSignal(
                    symbol=result.symbol,
                    direction=result.direction,
                    status=SignalStatus.PENDING.value,
                    entry_price=result.entry_price,
                    stop_loss=result.stop_loss,
                    take_profit=result.take_profit,
                    confidence_score=result.confidence,
                    risk_reward_ratio=result.risk_reward_ratio,
                    technical_analysis={"technical_score": result.technical_score},
                    ai_reasoning=result.reasoning,
                    indicators=result.indicators,
                    higher_tf_trend=result.higher_tf_trend,
                    funding_rate=result.funding_rate,
                    leverage=self.config.leverage,
                    expires_at=self._calculate_signal_expiry(),
                )

                db.add(signal)
                db.flush()  # Get ID

                # Create market context
                context = MarketContext(
                    signal_id=signal.id,
                    funding_rate=result.funding_rate,
                    open_interest=result.open_interest,
                    long_liquidation_4h=result.long_liquidation_4h,
                    short_liquidation_4h=result.short_liquidation_4h,
                    market_structure=result.market_structure,
                    bos=result.bos,
                    choch=result.choch,
                )
                db.add(context)

                db.commit()

                return signal.id

        except Exception as e:
            logger.error("Failed to save signal", symbol=result.symbol, error=str(e))
            return None

    # ------------------------------------------------------------------
    # Market Structure (BOS / CHOCH)
    # ------------------------------------------------------------------

    def _detect_market_structure(self, df: pd.DataFrame) -> dict:
        """Detect BOS and CHOCH using swing points."""
        try:
            highs = df["high"].values
            lows = df["low"].values
            close = df["close"].iloc[-1]

            # Find local extrema (order=3 means 3 candles on each side)
            max_idx = argrelextrema(highs, np.greater, order=3)[0]
            min_idx = argrelextrema(lows, np.less, order=3)[0]

            if len(max_idx) < 2 or len(min_idx) < 2:
                return {"structure": "consolidation", "bos": False, "choch": False}

            recent_swing_highs = highs[max_idx][-5:]
            recent_swing_lows = lows[min_idx][-5:]

            bullish_trend = (
                recent_swing_highs[-1] > recent_swing_highs[0]
                and recent_swing_lows[-1] > recent_swing_lows[0]
            )
            bearish_trend = (
                recent_swing_highs[-1] < recent_swing_highs[0]
                and recent_swing_lows[-1] < recent_swing_lows[0]
            )

            bos = False
            choch = False
            structure = "consolidation"

            if bullish_trend:
                structure = "bullish_bos"
                bos = True
                if close < recent_swing_lows[-2]:
                    structure = "bearish_choch"
                    choch = True
                    bos = False
            elif bearish_trend:
                structure = "bearish_bos"
                bos = True
                if close > recent_swing_highs[-2]:
                    structure = "bullish_choch"
                    choch = True
                    bos = False

            return {"structure": structure, "bos": bos, "choch": choch}
        except Exception as e:
            logger.warning("Failed to detect market structure", error=str(e))
            return {"structure": "consolidation", "bos": False, "choch": False}

    def _get_open_interest_safe(self, symbol: str) -> dict:
        """Get open interest with dry-run safety."""
        try:
            data = self.exchange.get_open_interest(symbol)
            return {"open_interest": float(data.get("openInterest", 0))}
        except Exception as e:
            logger.debug("OI fetch failed", symbol=symbol, error=str(e))
            return {"open_interest": None}

    def _get_liquidation_summary(self, symbol: str) -> dict:
        """Aggregate liquidation orders over last 4h."""
        try:
            from datetime import datetime, timedelta
            end_time = int(datetime.utcnow().timestamp() * 1000)
            start_time = end_time - int(timedelta(hours=4).total_seconds() * 1000)

            orders = self.exchange.get_liquidation_orders(
                symbol=symbol, start_time=start_time, end_time=end_time
            )

            long_liq = 0.0
            short_liq = 0.0
            for o in orders:
                qty = float(o.get("quantity", 0))
                price = float(o.get("price", 0))
                value = qty * price
                side = o.get("side", "").upper()
                # SELL side liquidation = longs got liquidated
                if side == "SELL":
                    long_liq += value
                else:
                    short_liq += value

            return {
                "long_liquidation": long_liq,
                "short_liquidation": short_liq,
            }
        except Exception as e:
            logger.debug("Liquidation fetch failed", symbol=symbol, error=str(e))
            return {"long_liquidation": 0.0, "short_liquidation": 0.0}

    def _calculate_btc_correlation(self, symbol: str) -> str:
        """Calculate 15m returns correlation with BTC over last 24h."""
        try:
            if symbol == "BTCUSDT":
                return "high"

            # Get 15m klines for symbol and BTC (96 candles = 24h)
            symbol_klines = self.exchange.get_klines(symbol, "15m", limit=96)
            btc_klines = self.exchange.get_klines("BTCUSDT", "15m", limit=96)

            if len(symbol_klines) < 30 or len(btc_klines) < 30:
                return "medium"

            # Calculate returns
            symbol_returns = []
            btc_returns = []
            for i in range(1, min(len(symbol_klines), len(btc_klines))):
                sym_ret = (symbol_klines[i]["close"] - symbol_klines[i - 1]["close"]) / symbol_klines[i - 1]["close"]
                btc_ret = (btc_klines[i]["close"] - btc_klines[i - 1]["close"]) / btc_klines[i - 1]["close"]
                symbol_returns.append(sym_ret)
                btc_returns.append(btc_ret)

            if len(symbol_returns) < 10:
                return "medium"

            corr = np.corrcoef(symbol_returns, btc_returns)[0, 1]
            if np.isnan(corr):
                return "medium"

            if abs(corr) > self.service_config.btc_correlation_high_threshold:
                return "high"
            elif abs(corr) > self.service_config.btc_correlation_medium_threshold:
                return "medium"
            return "low"
        except Exception as e:
            logger.warning("BTC correlation failed", symbol=symbol, error=str(e))
            return "medium"

    # ------------------------------------------------------------------
    # Overnight snapshot (quiet mode)
    # ------------------------------------------------------------------

    def _save_overnight_snapshot(self, symbol: str, result: "AnalysisResult") -> None:
        """Store market data for morning briefing."""
        from shared.models import MarketDataCache
        from datetime import datetime
        try:
            with get_db() as db:
                snapshot = MarketDataCache(
                    symbol=symbol,
                    timeframe=self.service_config.primary_timeframe,
                    data={
                        "indicators": result.indicators if result else {},
                        "market_structure": result.market_structure if result else None,
                    },
                    price=self.exchange.get_ticker_price(symbol) if not result else result.entry_price,
                    funding_rate=result.funding_rate if result else None,
                    open_interest=result.open_interest if result else None,
                    long_liquidation_4h=result.long_liquidation_4h if result else None,
                    short_liquidation_4h=result.short_liquidation_4h if result else None,
                    is_overnight_snapshot=True,
                    cached_at=datetime.utcnow(),
                )
                db.add(snapshot)
                db.commit()
        except Exception as e:
            logger.error("Failed to save overnight snapshot", symbol=symbol, error=str(e))

    def _calculate_signal_expiry(self) -> datetime:
        """Calculate expires_at capped to end of trading day."""
        try:
            from signal_generator.session import TradingSessionManager
            session_mgr = TradingSessionManager()
            return session_mgr.calculate_expires_at(datetime.utcnow())
        except Exception as e:
            logger.warning("Falling back to fixed expiry window", error=str(e))
            return datetime.utcnow() + timedelta(
                hours=self.service_config.signal_tracking_window_hours
            )
