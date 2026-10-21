"""Market scanner and signal generator with Phase 1 Enhanced Architecture."""

import asyncio
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd

from shared.binance_client import AsyncBinanceFuturesClient, BinanceFuturesClient
from shared.config import get_config
from shared.database import get_db
from shared.events import SignalRawEvent
from shared.logger import get_logger
from shared.models import (
    TradeSignal,
    SignalStatus,
    MarketContext,
    ExecutedTrade,
    TradeStatus,
    MarketDataCache,
)
from shared.mq import RabbitMQClient, ROUTING_KEY_SIGNAL_RAW
from shared.scanner_config import ScannerConfig, load_scanner_config
from shared.timeutil import to_naive_utc

from signal_generator.analysis import (  # noqa: F401  (AnalysisResult is re-exported)
    AnalysisContext,
    AnalysisResult,
    analyze_frame,
    blocked_by_daily_limit,
    closed_only,
    floor_to,
    floor_to_15m,
    to_utc_ms,
)
from signal_generator.config import service_config

logger = get_logger(__name__)


class MarketScanner:
    """Scans market for trading signals using multi-factor Phase 1 engine."""

    def __init__(
        self,
        async_exchange: Optional[AsyncBinanceFuturesClient] = None,
        exchange: Optional[BinanceFuturesClient] = None,
        scanner_config: Optional[ScannerConfig] = None,
    ):
        self.async_exchange = async_exchange or AsyncBinanceFuturesClient()
        self.exchange = exchange or BinanceFuturesClient()
        self.config = get_config()
        self.service_config = service_config
        self.scanner_config = scanner_config or load_scanner_config()  # SCANNER_CONFIG_PATH; unset = defaults (E00)
        if self.scanner_config.direction_override is not None:
            raise ValueError("direction_override is a replay-only control and must not be used by live services")
        self._tick_sizes: Optional[dict[str, float]] = None
        self._tick_sizes_at: Optional[datetime] = None
        self.rejects: Counter = Counter()  # signals dropped by a guard (price_guard: degenerate levels on the tick grid)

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
        self, as_of: datetime
    ) -> tuple[Optional[pd.DataFrame], Optional[pd.DataFrame]]:
        """BTC base-timeframe (~30 days, for correlation) and first-higher-timeframe (trend) candles, once per scan."""
        cfg = self.scanner_config
        base_tf, htf1 = cfg.base_timeframe, cfg.higher[0]
        try:
            btc_base, btc_htf = await asyncio.gather(
                self.async_exchange.get_klines_paged("BTCUSDT", base_tf, cfg.base_window_bars + 1),  # +1: the forming candle
                self.async_exchange.get_klines("BTCUSDT", htf1, limit=cfg.btc_htf_window_bars + 1),
                return_exceptions=True,
            )
            df_base = pd.DataFrame(btc_base) if not isinstance(btc_base, Exception) and btc_base else None
            df_htf = pd.DataFrame(btc_htf) if not isinstance(btc_htf, Exception) and btc_htf else None
            return closed_only(df_base, base_tf, as_of), closed_only(df_htf, htf1, as_of)
        except Exception as e:
            logger.warning("Failed to fetch BTC context", error=str(e))
            return None, None

    async def _get_tick_size(self, symbol: str) -> Optional[float]:
        """Price tick size from exchange info (cached for a day)."""
        now = datetime.now(timezone.utc)
        if self._tick_sizes is None or (self._tick_sizes_at and now - self._tick_sizes_at > timedelta(days=1)):
            try:
                info = await self.async_exchange.get_exchange_info()
                self._tick_sizes = {
                    s["symbol"]: float(f["tickSize"])
                    for s in info.get("symbols", [])
                    for f in s.get("filters", [])
                    if f.get("filterType") == "PRICE_FILTER"
                }
                self._tick_sizes_at = now
            except Exception as e:
                logger.warning("Could not load exchange info for tick sizes", error=str(e))
                self._tick_sizes = self._tick_sizes or {}
                self._tick_sizes_at = now - timedelta(hours=23)  # retry in an hour
        return (self._tick_sizes or {}).get(symbol)

    async def analyze_symbol(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
        df_btc_base: Optional[pd.DataFrame] = None,
        df_btc_htf: Optional[pd.DataFrame] = None,
    ) -> Optional[AnalysisResult]:
        """Live path: load candles and market data, build the context, call the pure ``analyze_frame``."""
        cfg = self.scanner_config
        try:
            as_of = as_of or floor_to(datetime.now(timezone.utc), cfg.base_timeframe)
            as_of_ms = to_utc_ms(as_of)
            if cfg.one_signal_per_symbol_per_day and blocked_by_daily_limit(cfg, self._last_signal_ts(symbol), as_of):
                return None

            k_15m, k_1h, k_4h, funding_data, oi_data, oi_hist, liq = await asyncio.gather(
                self.async_exchange.get_klines_paged(symbol, cfg.base_timeframe, cfg.base_window_bars + 1),
                self.async_exchange.get_klines(symbol, cfg.higher[0], limit=cfg.htf1_window_bars + 1),
                self.async_exchange.get_klines(symbol, cfg.higher[1], limit=cfg.htf2_window_bars + 1),
                self.async_exchange.get_funding_rate(symbol),
                self.async_exchange.get_open_interest(symbol),
                self.async_exchange.get_open_interest_hist(symbol, "15m", 20),
                self._get_liquidation_summary_async(symbol, as_of_ms),
                return_exceptions=True,
            )

            if isinstance(k_15m, Exception) or not k_15m or len(k_15m) < 50:
                logger.debug("Insufficient 15m klines for symbol", symbol=symbol)
                return None

            def frame(k):
                return pd.DataFrame(k) if not isinstance(k, Exception) and k else None

            oi_now = oi_data.get("open_interest") if not isinstance(oi_data, Exception) and oi_data else None
            oi_4h_ago = None
            if not isinstance(oi_hist, Exception) and oi_hist:
                target = as_of_ms - 4 * 3600 * 1000
                older = [x for x in oi_hist if x["timestamp"] <= target]
                oi_4h_ago = older[-1]["open_interest"] if older else None

            ctx = AnalysisContext(
                symbol=symbol,
                as_of=as_of,
                funding_rate=funding_data.get("funding_rate") if not isinstance(funding_data, Exception) and funding_data else None,
                open_interest=oi_now if oi_now else None,
                open_interest_4h_ago=oi_4h_ago,
                liquidations=None if isinstance(liq, Exception) else liq,
                df_btc_base=df_btc_base,
                df_btc_htf=df_btc_htf,
                tick_size=await self._get_tick_size(symbol),
                rejects=self.rejects,
                dry_run=self.config.dry_run,
                min_confidence=self.service_config.min_confidence,
                min_confluence=self.service_config.min_confluence,
                trading_timezone=self.config.trading_timezone,
            )
            return analyze_frame(pd.DataFrame(k_15m), frame(k_1h), frame(k_4h), ctx, cfg)

        except Exception as e:
            logger.error("Failed to analyze symbol", symbol=symbol, error=str(e))
            return None

    def _last_signal_ts(self, symbol: str) -> Optional[datetime]:
        """signal_ts of the symbol's latest signal (for the one-signal-per-day rule); None when there is none."""
        with get_db() as db:
            row = db.query(TradeSignal.signal_ts).filter(
                TradeSignal.symbol == symbol, TradeSignal.signal_ts.isnot(None)
            ).order_by(TradeSignal.signal_ts.desc()).first()
        return row[0].replace(tzinfo=timezone.utc) if row and row[0] else None

    async def _get_liquidation_summary_async(self, symbol: str, as_of_ms: int) -> Optional[dict]:
        """Liquidations over the hour before as_of; None when there is no data source (DRY_RUN / endpoint error)."""
        if self.config.dry_run:
            return None
        try:
            orders = await self.async_exchange.get_liquidation_orders(
                symbol=symbol, start_time=as_of_ms - 3600 * 1000, end_time=as_of_ms
            )
            long_liq = short_liq = 0.0
            for o in orders:
                value = float(o.get("quantity", 0.0)) * float(o.get("price", 0.0))
                if o.get("side", "").upper() == "SELL":
                    long_liq += value
                else:
                    short_liq += value
            return {"long_liquidation": long_liq, "short_liquidation": short_liq}
        except Exception as e:
            logger.debug("Async liquidation fetch failed", symbol=symbol, error=str(e))
            return None

    async def scan_and_publish(self, mq_client: RabbitMQClient, quiet: bool = False) -> int:
        """Scan market asynchronously and publish signals to RabbitMQ."""
        start_time = datetime.now(timezone.utc)
        as_of = floor_to_15m(start_time)  # all symbols of a scan are analysed as of the same closed candle
        base_tf = self.scanner_config.base_timeframe
        if floor_to(start_time, base_tf) != as_of:  # a 1h base is analysed only by the first scan of each hour
            logger.debug("Scan skipped: not a base-timeframe boundary", base_timeframe=base_tf)
            return 0
        scan_id = uuid.uuid4().hex
        logger.info("Starting market scan (Phase 1 Engine)", quiet=quiet, scan_id=scan_id)

        symbols = await self.get_top_volume_symbols()
        signals_found = 0
        snapshots_saved = 0

        # Fetch BTC context once for the entire scan batch
        df_btc_base, df_btc_htf = await self._fetch_btc_context(as_of)

        # Run analysis concurrently across all symbols
        tasks = [
            self.analyze_symbol(symbol, as_of=as_of, df_btc_base=df_btc_base, df_btc_htf=df_btc_htf)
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
                        open_interest=res.open_interest,
                        technical_score=res.technical_score,
                        market_structure=market_structure_dict,
                        indicators=res.indicators,
                        confluences=res.confluences,
                        scan_id=scan_id,
                        signal_ts=res.signal_ts,
                        card_inputs=res.card_inputs.to_dict() if res.card_inputs else None,
                    )
                    await mq_client.publish(ROUTING_KEY_SIGNAL_RAW, raw_event)
                    signals_found += 1
                    logger.info(
                        "Signal published to news filter queue",
                        signal_id=signal_id,
                        scan_id=scan_id,
                        symbol=res.symbol,
                        direction=res.direction,
                        confidence=res.confidence,
                        confluences=res.confluences,
                    )

                    # Prometheus metrics (TASK-5.6)
                    try:
                        from shared.metrics import CONFIDENCE_SCORE, SIGNALS_TOTAL
                        CONFIDENCE_SCORE.observe(res.confidence)
                        SIGNALS_TOTAL.labels(status="pending", symbol=res.symbol, direction=res.direction).inc()
                    except Exception:
                        pass

        duration = (datetime.now(timezone.utc) - start_time).total_seconds()
        try:
            from shared.metrics import SCAN_DURATION_SECONDS
            SCAN_DURATION_SECONDS.observe(duration)
        except Exception:
            pass

        if self.rejects:
            logger.info("Signals dropped by guards (cumulative)", **dict(self.rejects))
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
                    },
                    ai_reasoning=result.reasoning,
                    indicators=result.indicators,
                    higher_tf_trend=result.higher_tf_trend,
                    funding_rate=result.funding_rate,
                    btc_correlation_at_signal=result.btc_correlation,
                    leverage=self.config.leverage,
                    expires_at=self._calculate_signal_expiry(),
                    signal_ts=to_naive_utc(result.signal_ts),
                    card_inputs=result.card_inputs.to_dict() if result.card_inputs else None,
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
