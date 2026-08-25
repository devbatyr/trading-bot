"""Trading signal generator based on technical analysis."""

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd

from binance_bot.analyzer.technical_analysis import (
    TechnicalIndicators,
    calculate_indicators,
    calculate_risk_levels,
    check_patterns,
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

            # Only generate signal if confidence is high enough
            if confidence < 60:
                logger.debug("Confidence too low", symbol=symbol, confidence=confidence)
                return None

            # Build reasoning
            reasoning = self._build_reasoning(indicators, patterns, direction)

            # News check (CryptoPanic community votes, no AI)
            news_impact = None
            try:
                from binance_bot.analyzer.news_analyzer import get_news_analyzer
                news_impact = get_news_analyzer().analyze_symbol(symbol)
            except Exception as e:
                logger.debug(f"News check skipped for {symbol}: {e}")

            if news_impact and news_impact.total_posts > 0:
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

            signal = TradingSignal(
                symbol=symbol,
                direction=direction,
                confidence=confidence,
                entry_price=risk_levels["entry"],
                stop_loss=risk_levels["stop_loss"],
                take_profit=risk_levels["take_profit"],
                risk_reward_ratio=risk_levels["risk_reward_ratio"],
                technical_score=technical_score,
                reasoning=reasoning,
                indicators={
                    "rsi": indicators.rsi,
                    "macd_trend": indicators.macd_trend,
                    "ema_trend": indicators.ema_trend,
                    "bb_position": indicators.bb_position,
                    "trend": indicators.trend,
                    "trend_strength": indicators.trend_strength,
                    "patterns": {k: v for k, v in patterns.items() if v},
                },
                risk_percent=self.config.risk_per_trade,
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
                expires_at=datetime.utcnow() + timedelta(hours=4),
            )
            db.add(db_signal)
            db.commit()
            db.refresh(db_signal)

            return db_signal