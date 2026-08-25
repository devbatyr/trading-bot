"""Trading signal generator based on technical analysis."""

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd

from binance_bot.analyzer.technical_analysis import (
    TechnicalIndicators,
    analyze_market_structure,
    calculate_indicators,
    calculate_risk_levels,
    check_patterns,
    get_btc_dominance_trend,
    get_higher_tf_trend,
)
from binance_bot.core.config import get_config
from binance_bot.core.database import (
    TradeSignal,
    SignalStatus,
    get_db,
)
from binance_bot.core.exchange_client import BinanceFuturesClient
from binance_bot.core.logger import logger


@dataclass
class TradingSignal:
    """Generated trading signal."""
    symbol: str
    direction: str  # long/short
    confidence: float  # 0-100

    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float

    technical_score: float

    reasoning: str
    indicators: Dict
    risk_percent: float
    position_size: Optional[float] = None

    # Higher timeframe & market context
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    funding_adjustment: Optional[float] = None
    btc_correlation: Optional[str] = None
    market_context: Optional[Dict] = None

    # News
    news_sentiment: Optional[str] = None
    news_titles: Optional[List[str]] = None

    def to_dict(self) -> Dict:
        """Convert to dictionary."""
        return asdict(self)


class SignalGenerator:
    """Generates trading signals from market analysis."""

    def __init__(self, exchange_client: Optional[BinanceFuturesClient] = None):
        """Initialize signal generator."""
        self.config = get_config()
        self.exchange = exchange_client or BinanceFuturesClient()

    def analyze_symbol(self, symbol: str, timeframe: Optional[str] = None) -> Optional[TradingSignal]:
        """Analyze a single symbol and generate signal if conditions met."""
        timeframe = timeframe or self.config.timeframe

        try:
            # Get historical data
            klines = self.exchange.get_klines(symbol, interval=timeframe, limit=200)
            if len(klines) < 50:
                logger.warning("Insufficient data for analysis", symbol=symbol)
                return None

            df = pd.DataFrame(klines)

            # Calculate technical indicators
            indicators = calculate_indicators(df)

            # Check patterns
            patterns = check_patterns(df)

            # Analyze market structure (BOS/CHoCH)
            market_structure = analyze_market_structure(df, lookback=50)

            # Score the setup
            technical_score = self._calculate_technical_score(indicators, patterns)

            # Only proceed if technical score is decent
            if technical_score < 40:
                logger.debug("Technical score too low", symbol=symbol, score=technical_score)
                return None

            # Determine direction
            direction = self._determine_direction(indicators, patterns)
            if not direction:
                logger.debug("Could not determine direction", symbol=symbol)
                return None

            # Calculate risk levels
            risk_levels = calculate_risk_levels(df, indicators, direction)

            # Calculate confidence
            confidence = self._calculate_confidence(technical_score, indicators)
            original_confidence = confidence

            # --- Multi-Timeframe Analysis ---
            higher_tf = get_higher_tf_trend(self.exchange, symbol)
            tf_alignment = higher_tf.get("alignment", "unknown")

            if tf_alignment in ["bullish", "bearish"]:
                # Check if signal direction aligns with higher TF
                is_aligned = (
                    (direction == "long" and tf_alignment == "bullish")
                    or (direction == "short" and tf_alignment == "bearish")
                )
                if is_aligned:
                    confidence += self.config.higher_tf_alignment_boost
                    logger.info("Higher TF aligned", symbol=symbol, alignment=tf_alignment, boost=self.config.higher_tf_alignment_boost)
                else:
                    confidence -= self.config.higher_tf_conflict_penalty
                    logger.info("Higher TF conflict", symbol=symbol, alignment=tf_alignment, penalty=self.config.higher_tf_conflict_penalty)
            elif tf_alignment == "sideways":
                confidence -= 5
                logger.info("Higher TF sideways", symbol=symbol, penalty=5)

            # --- Funding Rate Analysis ---
            funding_info = {"rate": 0.0, "annualized": 0.0}
            funding_adjustment = 0.0
            try:
                funding_info = self.exchange.get_funding_rate(symbol)
                rate = funding_info.get("rate", 0.0)
                abs_rate = abs(rate)

                if abs_rate > self.config.funding_extreme_threshold:
                    multiplier = 2.0
                    base_adjustment = self.config.funding_adjustment_extreme
                elif abs_rate > self.config.funding_threshold:
                    multiplier = 1.0
                    base_adjustment = self.config.funding_adjustment_normal
                else:
                    base_adjustment = 0.0
                    multiplier = 0.0

                if base_adjustment > 0:
                    # Positive funding = longs pay shorts
                    if rate > 0 and direction == "long":
                        funding_adjustment = -base_adjustment * multiplier
                    elif rate > 0 and direction == "short":
                        funding_adjustment = base_adjustment * multiplier
                    elif rate < 0 and direction == "long":
                        funding_adjustment = base_adjustment * multiplier
                    elif rate < 0 and direction == "short":
                        funding_adjustment = -base_adjustment * multiplier

                    confidence += funding_adjustment
                    logger.info(
                        "Funding adjustment applied",
                        symbol=symbol,
                        rate=rate,
                        direction=direction,
                        adjustment=funding_adjustment,
                    )
            except Exception as e:
                logger.debug(f"Funding check skipped for {symbol}: {e}")

            # --- BTC Correlation Check ---
            btc_trend = get_btc_dominance_trend(self.exchange)
            btc_alignment = btc_trend.get("alignment", "unknown")
            btc_correlation = "neutral"

            if btc_alignment in ["bullish", "bearish"]:
                is_btc_aligned = (
                    (direction == "long" and btc_alignment == "bullish")
                    or (direction == "short" and btc_alignment == "bearish")
                )
                if not is_btc_aligned:
                    confidence -= 5
                    btc_correlation = "bearish" if direction == "long" else "bullish"
                    logger.info("BTC trend conflicts with signal", symbol=symbol, btc_alignment=btc_alignment, direction=direction)
                else:
                    btc_correlation = "bullish" if direction == "long" else "bearish"

            # --- Market Structure Analysis (BOS/CHoCH) ---
            structure = market_structure.get("structure", "unknown")
            bos = market_structure.get("bos", False)
            choch = market_structure.get("choch", False)

            if bos:
                # BOS confirms trend continuation
                is_bos_aligned = (
                    (direction == "long" and structure == "uptrend" and bos)
                    or (direction == "short" and structure == "downtrend" and bos)
                )
                if is_bos_aligned:
                    confidence += 8
                    logger.info("BOS confirms trend", symbol=symbol, structure=structure, direction=direction)

            if choch:
                # CHoCH might signal reversal - be cautious
                # If we're going against the CHoCH direction, it's a warning
                if structure == "uptrend" and choch and direction == "long":
                    confidence -= 15  # Bearish CHoCH, but we're going long
                    logger.warning("Bearish CHoCH detected, but going long", symbol=symbol)
                elif structure == "downtrend" and choch and direction == "short":
                    confidence -= 15  # Bullish CHoCH, but we're going short
                    logger.warning("Bullish CHoCH detected, but going short", symbol=symbol)
                elif choch and direction == "long" and structure == "downtrend":
                    # Bullish CHoCH + long = good
                    confidence += 12
                    logger.info("Bullish CHoCH confirms reversal up", symbol=symbol)
                elif choch and direction == "short" and structure == "uptrend":
                    # Bearish CHoCH + short = good
                    confidence += 12
                    logger.info("Bearish CHoCH confirms reversal down", symbol=symbol)

            # --- Open Interest Analysis ---
            oi_info = {"open_interest": 0.0, "oi_change_24h": 0.0}
            if self.config.oi_analysis_enabled:
                try:
                    # Get current OI from ticker (24h stats include OI change)
                    ticker = self.exchange.get_24h_volumes()  # Actually we need OI specifically
                    # For now use simplified OI data - in production would use historical comparison
                    oi_data = self.exchange.get_open_interest(symbol)
                    if oi_data:
                        oi_info["open_interest"] = oi_data.get("open_interest", 0.0)

                        # OI rising with price = strong trend confirmation
                        # OI falling = potential reversal
                        logger.info("OI data fetched", symbol=symbol, oi=oi_info["open_interest"])
                except Exception as e:
                    logger.debug(f"OI check skipped for {symbol}: {e}")

            # --- Liquidation Heatmap Analysis ---
            liq_info = {"long_liq_4h": 0.0, "short_liq_4h": 0.0, "heatmap": {}}
            if self.config.liquidation_analysis_enabled:
                try:
                    end_ms = int(__import__("time").time() * 1000)
                    start_ms = end_ms - (4 * 60 * 60 * 1000)  # 4 hours back

                    liq_orders = self.exchange.get_liquidation_orders(
                        symbol, limit=1000, start_time=start_ms, end_time=end_ms
                    )

                    if liq_orders:
                        for order in liq_orders:
                            if order["side"] == "BUY":  # Shorts got liquidated (good for longs)
                                liq_info["short_liq_4h"] += order.get("value_usd", 0)
                            else:  # SELL - Longs got liquidated (good for shorts)
                                liq_info["long_liq_4h"] += order.get("value_usd", 0)

                        # If recent long liquidations are high and we're going long,
                        # it might mean the flush is over and we can enter
                        # But if short liquidations are high, we might be late
                        if direction == "long" and liq_info["long_liq_4h"] > self.config.liquidation_threshold_usd:
                            confidence += 5  # Flush might be over
                            logger.info("High long liquidations detected", symbol=symbol, value=liq_info["long_liq_4h"])
                        elif direction == "short" and liq_info["short_liq_4h"] > self.config.liquidation_threshold_usd:
                            confidence += 5  # Short squeeze might be ending
                            logger.info("High short liquidations detected", symbol=symbol, value=liq_info["short_liq_4h"])

                except Exception as e:
                    logger.debug(f"Liquidation check skipped for {symbol}: {e}")

            # Clamp confidence to 0-100
            confidence = max(0, min(100, confidence))

            # Only generate signal if confidence is high enough
            if confidence < 60:
                logger.debug(
                    "Confidence too low after adjustments",
                    symbol=symbol,
                    original=original_confidence,
                    final=confidence,
                )
                return None

            # Build reasoning
            reasoning = self._build_reasoning(indicators, patterns, direction)
            reasoning += f"\n\nHigher TF: {tf_alignment}"
            reasoning += f"\nFunding rate: {funding_info.get('rate', 0.0):.4%} ({funding_info.get('annualized', 0.0):.1%} annualized)"
            reasoning += f"\nBTC correlation: {btc_correlation}"

            if self.config.oi_analysis_enabled and oi_info.get("open_interest"):
                reasoning += f"\nOpen Interest: {oi_info['open_interest']:,.0f}"

            if self.config.liquidation_analysis_enabled:
                if liq_info["long_liq_4h"] > 0:
                    reasoning += f"\nLong liquidations (4h): ${liq_info['long_liq_4h']:,.0f}"
                if liq_info["short_liq_4h"] > 0:
                    reasoning += f"\nShort liquidations (4h): ${liq_info['short_liq_4h']:,.0f}"

            # Add market structure
            reasoning += f"\n\nMarket Structure: {structure.upper()}"
            if bos:
                reasoning += " | BOS detected"
            if choch:
                reasoning += " | CHoCH detected"

            # News check (CryptoPanic community votes, no AI)
            news_impact = None
            news_sentiment = None
            news_titles = None
            try:
                from binance_bot.analyzer.news_analyzer import get_news_analyzer
                news_impact = get_news_analyzer().analyze_symbol(symbol)
            except Exception as e:
                logger.debug(f"News check skipped for {symbol}: {e}")

            if news_impact and news_impact.total_posts > 0:
                news_sentiment = news_impact.sentiment
                news_titles = list(news_impact.top_titles)
                if news_impact.is_blocking():
                    # Критически негативные новости — отменяем сигнал
                    logger.info(
                        "Signal blocked by negative news",
                        symbol=symbol,
                        sentiment=news_impact.sentiment,
                        titles=news_impact.top_titles[:1],
                    )
                    return None

                # Корректируем confidence по новостям
                confidence = max(0, min(100, confidence * (1 + news_impact.adjustment)))

                # Добавляем новости в reasoning
                news_lines = "\n".join(f"- {t}" for t in news_impact.top_titles)
                reasoning += (
                    f"\n\n📰 News sentiment: {news_impact.sentiment} "
                    f"({news_impact.total_posts} posts)\n{news_lines}"
                )

            # Re-check confidence после новостной коррекции
            if confidence < 60:
                logger.debug(
                    "Confidence dropped below threshold after news check",
                    symbol=symbol,
                    confidence=confidence,
                )
                return None

            # Convert indicators to JSON-serializable format
            def to_serializable(obj):
                """Convert numpy types and bool to Python native types."""
                if hasattr(obj, 'item'):  # numpy type
                    return obj.item()
                elif isinstance(obj, bool):
                    return bool(obj)
                elif isinstance(obj, dict):
                    return {k: to_serializable(v) for k, v in obj.items()}
                return obj

            serializable_patterns = {k: bool(v) for k, v in patterns.items() if v}

            signal = TradingSignal(
                symbol=symbol,
                direction=direction,
                confidence=float(confidence),
                entry_price=float(risk_levels["entry"]),
                stop_loss=float(risk_levels["stop_loss"]),
                take_profit=float(risk_levels["take_profit"]),
                risk_reward_ratio=float(risk_levels["risk_reward_ratio"]),
                technical_score=float(technical_score),
                reasoning=reasoning,
                indicators={
                    "rsi": to_serializable(indicators.rsi),
                    "macd_trend": indicators.macd_trend,
                    "ema_trend": indicators.ema_trend,
                    "bb_position": indicators.bb_position,
                    "trend": indicators.trend,
                    "trend_strength": to_serializable(indicators.trend_strength),
                    "patterns": serializable_patterns,
                },
                risk_percent=self.config.risk_per_trade,
                higher_tf_trend=tf_alignment,
                funding_rate=funding_info.get("rate"),
                funding_adjustment=funding_adjustment,
                btc_correlation=btc_correlation,
                market_context={
                    "higher_tf": higher_tf.get("timeframes", {}),
                    "btc_trend": btc_trend.get("alignment"),
                    "funding_rate": float(funding_info.get("rate", 0.0)),
                    "funding_annualized": float(funding_info.get("annualized", 0.0)),
                    "open_interest": float(oi_info.get("open_interest", 0.0)) if oi_info.get("open_interest") else None,
                    "long_liquidation_4h": float(liq_info.get("long_liq_4h", 0.0)),
                    "short_liquidation_4h": float(liq_info.get("short_liq_4h", 0.0)),
                    "market_structure": structure,
                    "bos": bool(bos),
                    "choch": bool(choch),
                },
                news_sentiment=news_sentiment,
                news_titles=news_titles,
            )

            logger.info(
                "Signal generated",
                symbol=symbol,
                direction=direction,
                confidence=confidence,
                technical_score=technical_score,
                entry=risk_levels["entry"],
                sl=risk_levels["stop_loss"],
                tp=risk_levels["take_profit"],
            )

            return signal

        except Exception as e:
            logger.error("Error analyzing symbol", symbol=symbol, error=str(e))
            return None

    def scan_market(self, symbols: Optional[List[str]] = None) -> List[TradingSignal]:
        """Scan multiple symbols for trading opportunities."""
        if symbols is None:
            symbols = self._get_default_symbols()

        # Фильтр по объёму: один запрос на весь рынок
        volumes = {}
        min_volume = getattr(self.config, "min_volume_24h", 0)
        if min_volume > 0:
            try:
                volumes = self.exchange.get_24h_volumes()
            except Exception as e:
                logger.warning(f"Could not fetch 24h volumes: {e}")

        signals = []

        for symbol in symbols:
            # Пропускаем малоликвидные тикеры
            vol = volumes.get(symbol, 0)
            if min_volume > 0 and vol < min_volume:
                logger.info(
                    "Symbol skipped: low 24h volume",
                    symbol=symbol,
                    volume_24h=vol,
                    min_volume=min_volume,
                )
                continue

            try:
                signal = self.analyze_symbol(symbol)
                if signal:
                    signals.append(signal)
            except Exception as e:
                logger.error("Error scanning symbol", symbol=symbol, error=str(e))
                continue

        # Sort by confidence
        signals.sort(key=lambda x: x.confidence, reverse=True)

        logger.info("Market scan complete", signals_found=len(signals))
        return signals

    def _calculate_technical_score(self, indicators: TechnicalIndicators, patterns: Dict) -> float:
        """Calculate technical analysis score (0-100)."""
        score = 50  # Start neutral

        # Trend alignment
        if indicators.trend == "uptrend":
            score += 15
        elif indicators.trend == "downtrend":
            score -= 15

        # Trend strength
        if indicators.trend_strength:
            score += indicators.trend_strength * 10

        # EMA alignment
        if indicators.ema_trend == "bullish_alignment":
            score += 10
        elif indicators.ema_trend == "bearish_alignment":
            score -= 10

        # MACD
        if indicators.macd_trend == "bullish":
            score += 10
        elif indicators.macd_trend == "bearish":
            score -= 10

        # RSI
        if indicators.rsi_signal == "oversold":
            score += 10  # Potential bounce
        elif indicators.rsi_signal == "overbought":
            score -= 10  # Potential pullback

        # Bollinger Bands
        if indicators.bb_position == "lower":
            score += 5
        elif indicators.bb_position == "upper":
            score -= 5

        # Volume
        if indicators.volume_trend == "above_average":
            score += 5

        # Patterns
        if patterns.get("bullish_engulfing") or patterns.get("hammer"):
            score += 10
        if patterns.get("bearish_engulfing") or patterns.get("shooting_star"):
            score -= 10

        # Clamp to 0-100
        return max(0, min(100, score))

    def _determine_direction(self, indicators: TechnicalIndicators, patterns: Dict) -> Optional[str]:
        """Determine trade direction based on indicators."""
        bullish_signals = 0
        bearish_signals = 0

        # Trend
        if indicators.trend == "uptrend":
            bullish_signals += 2
        elif indicators.trend == "downtrend":
            bearish_signals += 2

        # EMA
        if indicators.ema_trend in ["bullish_alignment", "short_bullish"]:
            bullish_signals += 1
        elif indicators.ema_trend in ["bearish_alignment", "short_bearish"]:
            bearish_signals += 1

        # MACD
        if indicators.macd_trend == "bullish":
            bullish_signals += 1
        elif indicators.macd_trend == "bearish":
            bearish_signals += 1

        # RSI
        if indicators.rsi_signal == "oversold":
            bullish_signals += 1  # Potential reversal up
        elif indicators.rsi_signal == "overbought":
            bearish_signals += 1  # Potential reversal down

        # Bollinger
        if indicators.bb_position == "lower":
            bullish_signals += 1
        elif indicators.bb_position == "upper":
            bearish_signals += 1

        # Patterns
        if patterns.get("bullish_engulfing") or patterns.get("hammer"):
            bullish_signals += 2
        if patterns.get("bearish_engulfing") or patterns.get("shooting_star"):
            bearish_signals += 2

        # Decide
        if bullish_signals >= 4 and bullish_signals > bearish_signals + 1:
            return "long"
        elif bearish_signals >= 4 and bearish_signals > bullish_signals + 1:
            return "short"

        return None

    def _calculate_confidence(self, technical_score: float, indicators: TechnicalIndicators) -> float:
        """Calculate overall confidence score."""
        confidence = technical_score

        # Boost confidence for strong trends
        if indicators.trend_strength and indicators.trend_strength > 0.7:
            confidence += 10

        # Boost for aligned indicators
        aligned = 0
        if indicators.macd_trend == indicators.trend:
            aligned += 1
        if indicators.ema_trend and indicators.trend in indicators.ema_trend:
            aligned += 1

        confidence += aligned * 5

        # Clamp
        return max(0, min(100, confidence))

    def _build_reasoning(self, indicators: TechnicalIndicators, patterns: Dict, direction: str) -> str:
        """Build human-readable reasoning for the signal."""
        reasons = []

        reasons.append(f"Overall trend: {indicators.trend or 'unknown'}")

        if indicators.ema_trend:
            reasons.append(f"EMA alignment: {indicators.ema_trend}")

        if indicators.macd_trend:
            reasons.append(f"MACD: {indicators.macd_trend}")

        if indicators.rsi_signal and indicators.rsi_signal != "neutral":
            reasons.append(f"RSI: {indicators.rsi_signal} ({indicators.rsi:.1f})")

        if indicators.bb_position:
            reasons.append(f"Bollinger Bands: price at {indicators.bb_position} band")

        if indicators.bb_squeeze:
            reasons.append("Bollinger Squeeze detected (potential breakout)")

        # Active patterns
        active_patterns = [k for k, v in patterns.items() if v]
        if active_patterns:
            reasons.append(f"Patterns: {', '.join(active_patterns)}")

        if direction == "long":
            reasons.append("Signal: LONG - Bullish confluence detected")
        else:
            reasons.append("Signal: SHORT - Bearish confluence detected")

        return "\n".join(reasons)

    def _get_default_symbols(self) -> List[str]:
        """Get default list of symbols to scan."""
        # Major crypto pairs
        majors = [
            "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
            "ADAUSDT", "AVAXUSDT", "DOTUSDT", "MATICUSDT", "LINKUSDT",
            "UNIUSDT", "LTCUSDT", "ATOMUSDT", "ETCUSDT", "XLMUSDT",
            "ALGOUSDT", "VETUSDT", "FILUSDT", "THETAUSDT", "EOSUSDT",
        ]

        # Filter by whitelist/blacklist
        if self.config.symbols_whitelist:
            return [s for s in majors if s in self.config.symbols_whitelist]

        return [s for s in majors if s not in self.config.symbols_blacklist]

    def create_database_signal(self, signal: TradingSignal) -> TradeSignal:
        """Create database record from trading signal."""
        from binance_bot.core.database import MarketContext

        with get_db() as db:
            # Create signal
            db_signal = TradeSignal(
                symbol=signal.symbol,
                direction=signal.direction,
                leverage=self.config.leverage,
                status=SignalStatus.PENDING,
                entry_price=signal.entry_price,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                confidence_score=signal.confidence,
                risk_reward_ratio=signal.risk_reward_ratio,
                risk_percent=signal.risk_percent,
                position_size=signal.position_size,
                ai_reasoning=signal.reasoning,
                indicators=signal.indicators,
                higher_tf_trend=signal.higher_tf_trend,
                funding_rate=signal.funding_rate,
                funding_adjustment=signal.funding_adjustment,
                btc_correlation_at_signal=signal.btc_correlation,
                outcome_recorded=False,
                expires_at=datetime.utcnow() + timedelta(hours=self.config.signal_tracking_window_hours),
            )
            db.add(db_signal)
            db.commit()
            db.refresh(db_signal)

            # Create market context record
            if signal.market_context:
                ctx = signal.market_context
                market_ctx = MarketContext(
                    signal_id=db_signal.id,
                    btc_1h_trend=ctx.get("btc_trend"),
                    funding_rate=ctx.get("funding_rate"),
                    funding_annualized=ctx.get("funding_annualized"),
                    open_interest=ctx.get("open_interest"),
                    long_liquidation_4h=ctx.get("long_liquidation_4h"),
                    short_liquidation_4h=ctx.get("short_liquidation_4h"),
                )
                db.add(market_ctx)
                db.commit()

            # Send Telegram notification (thread-safe; no-op when bot is not running)
            if self.config.telegram_enabled:
                try:
                    from binance_bot.telegram_bot import get_telegram_bot  # lazy import avoids circular dep

                    bot = get_telegram_bot()
                    if bot:
                        bot.notify_signal_sync(signal, db_signal.id)
                except Exception as e:
                    logger.debug(f"Telegram notification failed: {e}")

            return db_signal