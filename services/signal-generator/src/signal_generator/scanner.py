"""Market scanner and signal generator with Phase 1 Enhanced Architecture."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import numpy as np
import pandas as pd
import pandas_ta as ta

from shared.binance_client import AsyncBinanceFuturesClient, BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.events import SignalCreatedEvent, SignalRawEvent
from shared.logger import get_logger
from shared.models import (
    TradeSignal,
    SignalStatus,
    MarketContext,
    ExecutedTrade,
    TradeStatus,
    MarketDataCache,
)
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_CREATED, ROUTING_KEY_SIGNAL_RAW

from signal_generator.config import service_config
from signal_generator.direction import DirectionDetector, DirectionVoteResult
from signal_generator.scoring import WeightedScoringEngine, ScoringResult
from signal_generator.indicators.structure import (
    MarketStructureAnalyzer,
    StructureAnalysis,
    OrderBlock,
)
from signal_generator.indicators.volatility import VolatilityAnalyzer, VolatilityMetrics
from signal_generator.indicators.candlesticks import (
    CandlestickPatternDetector,
    PatternResult,
)
from signal_generator.filters.correlation import DirectionalBTCCorrelation
from signal_generator.filters.liquidation import LiquidationAnalyzer
from signal_generator.filters.session_filter import SessionLiquidityFilter
from signal_generator.ml.preference_model import get_preference_model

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
    confluences: Optional[list[str]] = None
    order_block: Optional[dict] = None
    market_regime: Optional[str] = None
    candlestick_patterns: Optional[list[str]] = None
    volatility_metrics: Optional[dict] = None
    direction_factors: Optional[dict] = None
    trader_approval_prob: Optional[float] = None


class MarketScanner:
    """Scans market for trading signals using multi-factor Phase 1 engine."""

    def __init__(
        self,
        async_exchange: Optional[AsyncBinanceFuturesClient] = None,
        exchange: Optional[BinanceFuturesClient] = None,
    ):
        self.async_exchange = async_exchange or AsyncBinanceFuturesClient()
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        self.service_config = service_config

    async def close(self) -> None:
        """Close async exchange client connection."""
        await self.async_exchange.close()

    async def get_top_volume_symbols(self, limit: Optional[int] = None) -> list[str]:
        """Get symbols dynamically filtered by 24h volume and price activity (TASK-1.2)."""
        max_symbols = limit or self.service_config.max_symbols_to_scan
        try:
            tickers = await self.async_exchange.get_24hr_tickers()
            candidates = []
            for t in tickers:
                symbol = t.get("symbol", "")
                # Only USDT perpetual contracts
                if not symbol.endswith("USDT") or "_" in symbol:
                    continue

                quote_vol = float(t.get("quoteVolume", 0.0))
                if quote_vol < self.service_config.min_volume_24h:
                    continue

                price_change_pct = abs(float(t.get("priceChangePercent", 0.0)))
                # Rank by combined liquidity and momentum
                score = quote_vol * (1.0 + price_change_pct / 100.0)
                candidates.append((symbol, score, quote_vol))

            candidates.sort(key=lambda x: x[1], reverse=True)
            top_symbols = [c[0] for c in candidates]

            # Merge with core watchlist and dynamic Redis watchlist (TASK-5.5)
            watchlist = list(self.service_config.watchlist or ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
            try:
                import redis
                r = redis.from_url(self.config.redis_url, decode_responses=True)
                custom_wl = list(r.smembers("trading:watchlist:set"))
                if custom_wl:
                    watchlist = list(dict.fromkeys(watchlist + custom_wl))
            except Exception:
                pass
            final_symbols = list(dict.fromkeys(watchlist + top_symbols))[:max_symbols]

            logger.info(
                "Dynamic universe selected",
                total_evaluated=len(candidates),
                selected_count=len(final_symbols),
                top_5=final_symbols[:5],
            )
            return final_symbols

        except Exception as e:
            logger.error("Failed to fetch dynamic symbols, using fallback", error=str(e))
            common_pairs = [
                "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
                "ADAUSDT", "DOGEUSDT", "MATICUSDT", "DOTUSDT", "LTCUSDT",
                "AVAXUSDT", "LINKUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT",
            ]
            return common_pairs[:max_symbols]

    async def _fetch_btc_context(
        self,
    ) -> tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], str]:
        """Fetch BTC klines once per scan cycle for correlation and macro trend."""
        try:
            btc_15m, btc_1h = await asyncio.gather(
                self.async_exchange.get_klines("BTCUSDT", "15m", limit=100),
                self.async_exchange.get_klines("BTCUSDT", "1h", limit=50),
                return_exceptions=True,
            )
            df_btc_15m = pd.DataFrame(btc_15m) if not isinstance(btc_15m, Exception) and btc_15m else None
            df_btc_1h = pd.DataFrame(btc_1h) if not isinstance(btc_1h, Exception) and btc_1h else None

            # Determine BTC macro trend from 1h EMA
            btc_trend = "neutral"
            if df_btc_1h is not None and len(df_btc_1h) >= 30:
                ema_20 = ta.ema(df_btc_1h["close"], length=20).iloc[-1]
                ema_50 = ta.ema(df_btc_1h["close"], length=50).iloc[-1]
                close = df_btc_1h["close"].iloc[-1]
                if close > ema_20 > ema_50:
                    btc_trend = "bullish"
                elif close < ema_20 < ema_50:
                    btc_trend = "bearish"

            return df_btc_15m, df_btc_1h, btc_trend
        except Exception as e:
            logger.warning("Failed to fetch BTC context", error=str(e))
            return None, None, "neutral"

    async def analyze_symbol(
        self,
        symbol: str,
        df_btc: Optional[pd.DataFrame] = None,
        btc_trend: str = "neutral",
    ) -> Optional[AnalysisResult]:
        """Analyze a single symbol asynchronously across all Phase 1 engines."""
        try:
            # 1. Fetch klines, funding rate, and open interest concurrently
            klines_15m_task = self.async_exchange.get_klines(
                symbol, interval=self.service_config.primary_timeframe, limit=200
            )
            klines_1h_task = self.async_exchange.get_klines(symbol, interval="1h", limit=60)
            klines_4h_task = self.async_exchange.get_klines(symbol, interval="4h", limit=50)
            funding_task = self.async_exchange.get_funding_rate(symbol)
            oi_task = self.async_exchange.get_open_interest(symbol)

            k_15m, k_1h, k_4h, funding_data, oi_data = await asyncio.gather(
                klines_15m_task,
                klines_1h_task,
                klines_4h_task,
                funding_task,
                oi_task,
                return_exceptions=True,
            )

            if isinstance(k_15m, Exception) or not k_15m or len(k_15m) < 50:
                logger.debug("Insufficient 15m klines for symbol", symbol=symbol)
                return None

            df_15m = pd.DataFrame(k_15m)
            df_1h = pd.DataFrame(k_1h) if not isinstance(k_1h, Exception) and k_1h else None
            df_4h = pd.DataFrame(k_4h) if not isinstance(k_4h, Exception) and k_4h else None

            funding_rate = (
                funding_data.get("funding_rate")
                if not isinstance(funding_data, Exception) and funding_data
                else None
            )
            open_interest = (
                oi_data.get("open_interest")
                if not isinstance(oi_data, Exception) and oi_data
                else None
            )

            # 2. Indicators Calculation (15m)
            indicators = self._calculate_indicators(df_15m)

            # 3. Higher Timeframe Trend Alignment (1h & 4h)
            higher_tf = self._determine_higher_tf_trend(df_1h, df_4h)

            # 4. Volatility Regime & Adaptive Parameters (TASK-1.9)
            vol_metrics = VolatilityAnalyzer.analyze(df_15m)
            if vol_metrics.market_regime == "choppy":
                logger.debug("Skipping symbol in choppy regime", symbol=symbol)
                return None

            # 5. Multi-Timeframe Market Structure & Order Blocks (TASK-1.8)
            structure_res = MarketStructureAnalyzer.analyze_structure(df_15m, df_1h)

            # 6. Multi-Factor Direction Determination (TASK-1.3)
            dir_res = DirectionDetector.determine_direction(
                indicators=indicators,
                df=df_15m,
                market_structure=structure_res.structure,
                higher_tf_trend=higher_tf,
            )
            if not dir_res.direction:
                logger.debug("No directional conviction", symbol=symbol, summary=dir_res.summary)
                return None
            direction = dir_res.direction

            # Structural filter: skip if direction strictly opposes active BOS without CHOCH
            if structure_res.bos and not structure_res.choch:
                if direction == "long" and "bearish" in structure_res.structure:
                    return None
                if direction == "short" and "bullish" in structure_res.structure:
                    return None

            # 7. Candlestick Pattern Recognition (TASK-1.10)
            is_near_ob = bool(structure_res.order_block and structure_res.order_block.is_retested)
            patterns = CandlestickPatternDetector.detect_patterns(df_15m, near_key_level=is_near_ob)
            pattern_bonus = sum(
                p.confidence_bonus
                for p in patterns
                if (direction == "long" and p.direction == "bullish")
                or (direction == "short" and p.direction == "bearish")
            )
            pattern_names = [p.name for p in patterns]

            # 8. Relative Liquidation & Washout Evaluation (TASK-1.5)
            liq_summary = await self._get_liquidation_summary_async(symbol)
            liq_bonus, liq_desc = LiquidationAnalyzer.evaluate_washout(
                df=df_15m,
                direction=direction,
                liquidation_data=liq_summary,
                dry_run=self.config.dry_run,
            )

            # 9. Directional BTC Correlation (TASK-1.4)
            if df_btc is not None:
                corr_val = DirectionalBTCCorrelation.calculate_correlation(df_15m, df_btc)
                btc_adj, btc_desc = DirectionalBTCCorrelation.evaluate_adjustment(
                    symbol=symbol,
                    direction=direction,
                    correlation=corr_val,
                    btc_trend=btc_trend,
                )
                if symbol.upper() == "BTCUSDT":
                    btc_corr_label = "exempt"
                elif abs(corr_val) >= 0.7:
                    btc_corr_label = "high"
                elif abs(corr_val) >= 0.3:
                    btc_corr_label = "medium"
                else:
                    btc_corr_label = "low"
            else:
                corr_val = 0.5
                btc_adj, btc_desc = 0.0, "BTC correlation neutral"
                btc_corr_label = "medium"

            # 10. Normalized Weighted Scoring & Confluence Engine (TASK-1.6 & 1.7)
            scoring_res = WeightedScoringEngine.evaluate(
                df=df_15m,
                indicators=indicators,
                direction=direction,
                higher_tf_trend=higher_tf,
                market_structure=structure_res.structure,
                funding_rate=funding_rate,
                oi_data={"open_interest": open_interest},
                min_confluence=self.service_config.min_confluence,
            )

            # Hard cutoff: minimum independent confirmations
            if not scoring_res.confluence_passed:
                logger.debug(
                    "Confluence requirement not met",
                    symbol=symbol,
                    count=scoring_res.confluence_count,
                    required=self.service_config.min_confluence,
                )
                return None

            # 11. Final Confidence Calculation
            confidence = scoring_res.total_score
            confidence += btc_adj
            confidence += liq_bonus
            confidence += pattern_bonus
            confidence += (dir_res.confidence_factor * 5.0)  # Conviction bonus

            # Session Liquidity Adjustment (TASK-1.9)
            session_threshold_adj, session_desc = SessionLiquidityFilter.get_session_adjustment()
            effective_min_confidence = self.service_config.min_confidence + session_threshold_adj

            confidence = max(0.0, min(100.0, confidence))

            if confidence < effective_min_confidence:
                logger.debug(
                    "Confidence below session threshold",
                    symbol=symbol,
                    confidence=confidence,
                    effective_threshold=effective_min_confidence,
                )
                return None

            # 12. Adaptive Risk Levels (ATR & Order Blocks)
            entry, sl, tp, rr_ratio = self._calculate_adaptive_risk_levels(
                df=df_15m,
                direction=direction,
                vol_metrics=vol_metrics,
                order_block=structure_res.order_block,
            )

            # 13. Build Comprehensive Reasoning
            reasoning_parts = [
                f"{dir_res.summary}",
                f"Score: {scoring_res.total_score:.1f} ({', '.join(scoring_res.confluences)})",
                f"Regime: {vol_metrics.market_regime.upper()} (ADX {vol_metrics.adx})",
            ]
            if pattern_names:
                reasoning_parts.append(f"Patterns: {', '.join(pattern_names)}")
            if structure_res.order_block:
                reasoning_parts.append(
                    f"OB: {structure_res.order_block.type} [{structure_res.order_block.low:.4f} - {structure_res.order_block.high:.4f}]"
                )
            reasoning_parts.append(btc_desc)
            if liq_desc != "No liquidation cascade detected":
                reasoning_parts.append(liq_desc)
            reasoning_parts.append(session_desc)

            reasoning = " | ".join(reasoning_parts)

            ob_dict = (
                {
                    "type": structure_res.order_block.type,
                    "low": structure_res.order_block.low,
                    "high": structure_res.order_block.high,
                    "is_retested": structure_res.order_block.is_retested,
                }
                if structure_res.order_block
                else None
            )

            # Predict trader approval probability (TASK-4.1)
            pref_model = get_preference_model()
            trader_prob = pref_model.predict_approval_probability(
                signal_data={
                    "technical_score": scoring_res.total_score,
                    "confidence_score": confidence,
                    "risk_reward_ratio": rr_ratio,
                    "direction": direction,
                    "higher_tf_trend": higher_tf,
                    "funding_rate": float(funding_rate) if funding_rate is not None else 0.0,
                    "btc_correlation_at_signal": btc_corr_label,
                    "confluences": scoring_res.confluences,
                }
            )

            return AnalysisResult(
                symbol=symbol,
                direction=direction,
                confidence=round(confidence, 1),
                entry_price=round(entry, 6),
                stop_loss=round(sl, 6),
                take_profit=round(tp, 6),
                risk_reward_ratio=round(rr_ratio, 2),
                technical_score=round(scoring_res.total_score, 1),
                reasoning=reasoning,
                indicators=indicators,
                higher_tf_trend=higher_tf,
                funding_rate=float(funding_rate) if funding_rate is not None else None,
                market_structure=structure_res.structure,
                bos=structure_res.bos,
                choch=structure_res.choch,
                open_interest=float(open_interest) if open_interest is not None else None,
                long_liquidation_4h=liq_summary.get("long_liquidation"),
                short_liquidation_4h=liq_summary.get("short_liquidation"),
                btc_correlation=btc_corr_label,
                confluences=scoring_res.confluences,
                order_block=ob_dict,
                market_regime=vol_metrics.market_regime,
                candlestick_patterns=pattern_names,
                volatility_metrics={
                    "atr": vol_metrics.atr,
                    "atr_percentile": vol_metrics.atr_percentile,
                    "bb_width": vol_metrics.bb_width,
                    "is_squeeze": vol_metrics.is_squeeze,
                    "adx": vol_metrics.adx,
                    "sl_multiplier": vol_metrics.sl_multiplier,
                },
                direction_factors=dir_res.factors,
                trader_approval_prob=round(trader_prob, 3),
            )

        except Exception as e:
            logger.error("Failed to analyze symbol", symbol=symbol, error=str(e))
            return None

    def _calculate_indicators(self, df: pd.DataFrame) -> dict:
        """Calculate technical indicators with pandas-ta."""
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

        # Volume SMA
        vol_sma = ta.sma(volume, length=20)

        def _col(dframe, prefix: str):
            if dframe is None:
                return None
            for c in dframe.columns:
                if str(c).startswith(prefix):
                    return c
            return None

        def _f(v):
            try:
                if pd.isna(v):
                    return 0.0
                return float(v)
            except (TypeError, ValueError):
                return 0.0

        return {
            "rsi": _f(rsi.iloc[-1]) if rsi is not None and not rsi.empty else 50.0,
            "macd": _f(macd[_col(macd, "MACD_")].iloc[-1]) if macd is not None and _col(macd, "MACD_") else 0.0,
            "macd_signal": _f(macd[_col(macd, "MACDs_")].iloc[-1]) if macd is not None and _col(macd, "MACDs_") else 0.0,
            "macd_hist": _f(macd[_col(macd, "MACDh_")].iloc[-1]) if macd is not None and _col(macd, "MACDh_") else 0.0,
            "ema_20": _f(ema_20.iloc[-1]) if ema_20 is not None and not ema_20.empty else _f(close.iloc[-1]),
            "ema_50": _f(ema_50.iloc[-1]) if ema_50 is not None and not ema_50.empty else _f(close.iloc[-1]),
            "ema_200": _f(ema_200.iloc[-1]) if ema_200 is not None and not ema_200.empty else _f(close.iloc[-1]),
            "bb_upper": _f(bb[_col(bb, "BBU_")].iloc[-1]) if bb is not None and _col(bb, "BBU_") else _f(close.iloc[-1]),
            "bb_lower": _f(bb[_col(bb, "BBL_")].iloc[-1]) if bb is not None and _col(bb, "BBL_") else _f(close.iloc[-1]),
            "bb_middle": _f(bb[_col(bb, "BBM_")].iloc[-1]) if bb is not None and _col(bb, "BBM_") else _f(close.iloc[-1]),
            "atr": _f(atr.iloc[-1]) if atr is not None and not atr.empty else 0.0,
            "volume_sma": _f(vol_sma.iloc[-1]) if vol_sma is not None and not vol_sma.empty else _f(volume.iloc[-1]),
            "current_volume": _f(volume.iloc[-1]),
        }

    def _determine_higher_tf_trend(
        self, df_1h: Optional[pd.DataFrame], df_4h: Optional[pd.DataFrame]
    ) -> Optional[str]:
        """Determine higher timeframe trend alignment from 1h and 4h klines."""
        trend_1h = None
        trend_4h = None

        if df_1h is not None and len(df_1h) >= 20:
            ema_20_1h = ta.ema(df_1h["close"], length=20).iloc[-1]
            ema_50_1h = ta.ema(df_1h["close"], length=50).iloc[-1]
            trend_1h = "bullish" if ema_20_1h > ema_50_1h else "bearish"

        if df_4h is not None and len(df_4h) >= 20:
            ema_20_4h = ta.ema(df_4h["close"], length=20).iloc[-1]
            ema_50_4h = ta.ema(df_4h["close"], length=50).iloc[-1]
            trend_4h = "bullish" if ema_20_4h > ema_50_4h else "bearish"

        if trend_1h and trend_4h:
            if trend_1h == trend_4h:
                return f"aligned_{trend_1h}"
            return "mixed"
        return trend_1h or trend_4h

    def _calculate_adaptive_risk_levels(
        self,
        df: pd.DataFrame,
        direction: str,
        vol_metrics: VolatilityMetrics,
        order_block: Optional[OrderBlock] = None,
    ) -> tuple[float, float, float, float]:
        """Calculate entry, stop loss, take profit, and R:R using ATR and Order Blocks."""
        close = float(df["close"].iloc[-1])
        entry = close
        sl_distance = vol_metrics.atr * vol_metrics.sl_multiplier

        if direction == "long":
            stop_loss = entry - sl_distance
            # If bullish demand order block exists below entry, anchor SL safely beneath it
            if order_block and order_block.type == "bullish" and order_block.low < entry:
                ob_sl = order_block.low * 0.998
                if abs(entry - ob_sl) <= sl_distance * 1.5:
                    stop_loss = ob_sl

            actual_risk = entry - stop_loss
            take_profit = entry + (actual_risk * vol_metrics.min_risk_reward)
        else:  # short
            stop_loss = entry + sl_distance
            # If bearish supply order block exists above entry, anchor SL safely above it
            if order_block and order_block.type == "bearish" and order_block.high > entry:
                ob_sl = order_block.high * 1.002
                if abs(ob_sl - entry) <= sl_distance * 1.5:
                    stop_loss = ob_sl

            actual_risk = stop_loss - entry
            take_profit = entry - (actual_risk * vol_metrics.min_risk_reward)

        risk = abs(entry - stop_loss)
        reward = abs(take_profit - entry)
        rr_ratio = (reward / risk) if risk > 0 else vol_metrics.min_risk_reward

        return entry, stop_loss, take_profit, rr_ratio

    async def _get_liquidation_summary_async(self, symbol: str) -> dict:
        """Aggregate liquidation orders asynchronously over last 4h."""
        try:
            end_time = int(datetime.now(timezone.utc).timestamp() * 1000)
            start_time = end_time - int(timedelta(hours=4).total_seconds() * 1000)

            orders = await self.async_exchange.get_liquidation_orders(
                symbol=symbol, start_time=start_time, end_time=end_time
            )

            long_liq = 0.0
            short_liq = 0.0
            for o in orders:
                qty = float(o.get("quantity", 0.0))
                price = float(o.get("price", 0.0))
                value = qty * price
                side = o.get("side", "").upper()
                if side == "SELL":
                    long_liq += value
                else:
                    short_liq += value

            return {
                "long_liquidation": long_liq,
                "short_liquidation": short_liq,
            }
        except Exception as e:
            logger.debug("Async liquidation fetch failed", symbol=symbol, error=str(e))
            return {"long_liquidation": 0.0, "short_liquidation": 0.0}

    async def scan_and_publish(self, mq_client: RabbitMQClient, quiet: bool = False) -> int:
        """Scan market asynchronously and publish signals to RabbitMQ."""
        start_time = datetime.now(timezone.utc)
        logger.info("Starting market scan (Phase 1 Engine)", quiet=quiet)

        symbols = await self.get_top_volume_symbols()
        signals_found = 0
        snapshots_saved = 0

        # Fetch BTC context once for the entire scan batch
        df_btc_15m, df_btc_1h, btc_trend = await self._fetch_btc_context()

        # Run analysis concurrently across all symbols
        tasks = [
            self.analyze_symbol(symbol, df_btc=df_btc_15m, btc_trend=btc_trend)
            for symbol in symbols
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for symbol, res in zip(symbols, results):
            if isinstance(res, Exception):
                logger.warning("Error analyzing symbol", symbol=symbol, error=str(res))
                continue

            if quiet:
                self._save_overnight_snapshot(symbol, res)
                snapshots_saved += 1
                continue

            if res:
                signal_id = self._save_signal(res)
                if signal_id:
                    if self.config.llm_enabled:
                        market_structure_dict = {
                            "structure": res.market_structure,
                            "bos": res.bos,
                            "choch": res.choch,
                            "order_block": res.order_block,
                            "regime": res.market_regime,
                            "patterns": res.candlestick_patterns,
                            "btc_correlation": res.btc_correlation,
                        }
                        raw_event = SignalRawEvent(
                            signal_id=signal_id,
                            symbol=res.symbol,
                            direction=res.direction,
                            confidence=res.confidence,
                            entry_price=res.entry_price,
                            stop_loss=res.stop_loss,
                            take_profit=res.take_profit,
                            risk_reward_ratio=res.risk_reward_ratio,
                            higher_tf_trend=res.higher_tf_trend,
                            funding_rate=res.funding_rate,
                            technical_score=res.technical_score,
                            market_structure=market_structure_dict,
                            indicators=res.indicators,
                            confluences=res.confluences,
                            news_sentiment=res.news_sentiment,
                            news_titles=res.news_titles,
                            trader_approval_prob=res.trader_approval_prob,
                        )
                        await mq_client.publish(ROUTING_KEY_SIGNAL_RAW, raw_event)
                        signals_found += 1
                        logger.info(
                            "Signal published to LLM filter queue",
                            signal_id=signal_id,
                            symbol=res.symbol,
                            direction=res.direction,
                            confidence=res.confidence,
                            confluences=res.confluences,
                            trader_approval_prob=res.trader_approval_prob,
                        )
                    else:
                        event = SignalCreatedEvent(
                            signal_id=signal_id,
                            symbol=res.symbol,
                            direction=res.direction,
                            confidence=res.confidence,
                            entry_price=res.entry_price,
                            stop_loss=res.stop_loss,
                            take_profit=res.take_profit,
                            risk_reward_ratio=res.risk_reward_ratio,
                            higher_tf_trend=res.higher_tf_trend,
                            funding_rate=res.funding_rate,
                            technical_score=res.technical_score,
                            trader_approval_prob=res.trader_approval_prob,
                            llm_bypassed=True,
                        )
                        await mq_client.publish(ROUTING_KEY_SIGNAL_CREATED, event)
                        signals_found += 1
                        logger.info(
                            "Signal created and published (LLM bypass)",
                            signal_id=signal_id,
                            symbol=res.symbol,
                            direction=res.direction,
                            confidence=res.confidence,
                            confluences=res.confluences,
                            trader_approval_prob=res.trader_approval_prob,
                        )

                    # Prometheus metrics (TASK-5.6)
                    try:
                        from shared.metrics import CONFIDENCE_SCORE, SIGNALS_TOTAL
                        CONFIDENCE_SCORE.observe(res.confidence)
                        SIGNALS_TOTAL.labels(status="pending", symbol=res.symbol, direction=res.direction, grade="pending").inc()
                    except Exception:
                        pass

        duration = (datetime.now(timezone.utc) - start_time).total_seconds()
        try:
            from shared.metrics import SCAN_DURATION_SECONDS
            SCAN_DURATION_SECONDS.observe(duration)
        except Exception:
            pass

        logger.info(
            "Market scan completed",
            duration_seconds=round(duration, 2),
            symbols_scanned=len(symbols),
            signals_found=signals_found,
            snapshots_saved=snapshots_saved,
        )
        return signals_found

    def _save_signal(self, result: AnalysisResult) -> Optional[int]:
        """Save signal to database."""
        try:
            with get_db() as db:
                now = datetime.now(timezone.utc).replace(tzinfo=None)

                # Check for active pending or approved signal on this symbol
                existing_signal = db.query(TradeSignal).filter(
                    TradeSignal.symbol == result.symbol,
                    TradeSignal.status.in_([
                        SignalStatus.PENDING.value,
                        SignalStatus.APPROVED.value,
                    ]),
                    (TradeSignal.expires_at == None) | (TradeSignal.expires_at > now),
                ).first()

                if existing_signal:
                    logger.debug(
                        "Duplicate active signal found",
                        symbol=result.symbol,
                        status=existing_signal.status,
                        signal_id=existing_signal.id,
                    )
                    return None

                # Check for open executed trade on this symbol
                existing_trade = db.query(ExecutedTrade).filter(
                    ExecutedTrade.symbol == result.symbol,
                    ExecutedTrade.status == TradeStatus.OPEN.value,
                ).first()

                if existing_trade:
                    logger.debug(
                        "Open position already exists for symbol",
                        symbol=result.symbol,
                        trade_id=existing_trade.id,
                    )
                    return None

                signal = TradeSignal(
                    symbol=result.symbol,
                    direction=result.direction,
                    status=SignalStatus.PENDING.value,
                    entry_price=result.entry_price,
                    stop_loss=result.stop_loss,
                    take_profit=result.take_profit,
                    confidence_score=result.confidence,
                    risk_reward_ratio=result.risk_reward_ratio,
                    technical_analysis={
                        "technical_score": result.technical_score,
                        "confluences": result.confluences or [],
                        "confluence_count": len(result.confluences or []),
                        "order_block": result.order_block,
                        "market_regime": result.market_regime,
                        "patterns": result.candlestick_patterns or [],
                        "direction_factors": result.direction_factors or {},
                        "volatility_metrics": result.volatility_metrics or {},
                        "trader_approval_prob": result.trader_approval_prob,
                    },
                    ai_reasoning=result.reasoning,
                    indicators=result.indicators,
                    higher_tf_trend=result.higher_tf_trend,
                    funding_rate=result.funding_rate,
                    btc_correlation_at_signal=result.btc_correlation,
                    leverage=self.config.leverage,
                    expires_at=self._calculate_signal_expiry(),
                )

                db.add(signal)
                db.flush()

                # Save market context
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

    def _save_overnight_snapshot(self, symbol: str, result: Optional[AnalysisResult]) -> None:
        """Store market data for morning briefing (quiet mode)."""
        try:
            with get_db() as db:
                snapshot = MarketDataCache(
                    symbol=symbol,
                    timeframe=self.service_config.primary_timeframe,
                    data={
                        "indicators": result.indicators if result else {},
                        "market_structure": result.market_structure if result else None,
                        "market_regime": result.market_regime if result else None,
                    },
                    price=result.entry_price if result else None,
                    funding_rate=result.funding_rate if result else None,
                    open_interest=result.open_interest if result else None,
                    long_liquidation_4h=result.long_liquidation_4h if result else None,
                    short_liquidation_4h=result.short_liquidation_4h if result else None,
                    is_overnight_snapshot=True,
                    cached_at=datetime.now(timezone.utc).replace(tzinfo=None),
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
            return session_mgr.calculate_expires_at(datetime.now(timezone.utc))
        except Exception as e:
            logger.warning("Falling back to fixed expiry window", error=str(e))
            return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
                hours=self.service_config.signal_tracking_window_hours
            )
