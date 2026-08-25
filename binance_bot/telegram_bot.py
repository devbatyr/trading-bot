"""Telegram bot for trading signal notifications and control."""

import asyncio
from typing import Optional

from sqlalchemy import func
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from binance_bot.analyzer.signal_generator import TradingSignal
from binance_bot.core.config import get_config
from binance_bot.core.database import (
    SignalOutcome,
    SignalStatus,
    TradeSignal,
    get_db,
)
from binance_bot.core.exchange_client import BinanceFuturesClient
from binance_bot.core.logger import logger
from binance_bot.trading.order_manager import OrderManager, approve_signal_and_trade


class TradingTelegramBot:
    """Telegram bot for trading notifications and control."""

    def __init__(self, token: Optional[str] = None):
        """Initialize bot with token."""
        self.config = get_config()
        self.token = token or self.config.telegram_bot_token
        self.chat_id = self.config.telegram_chat_id
        self.application: Optional[Application] = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._futures: set = set()  # strong refs to run_coroutine_threadsafe futures
        self.exchange = BinanceFuturesClient()
        self.order_manager = OrderManager(self.exchange)

        if not self.token:
            logger.warning("Telegram bot token not configured")

    async def start(self):
        """Start the bot."""
        if not self.token:
            logger.error("Cannot start Telegram bot: no token")
            return

        self.loop = asyncio.get_running_loop()
        self.application = Application.builder().token(self.token).build()

        # Add handlers
        self.application.add_handler(CommandHandler("start", self.cmd_start))
        self.application.add_handler(CommandHandler("status", self.cmd_status))
        self.application.add_handler(CommandHandler("signals", self.cmd_signals))
        self.application.add_handler(CommandHandler("pending", self.cmd_pending))
        self.application.add_handler(CommandHandler("positions", self.cmd_positions))
        self.application.add_handler(CommandHandler("report", self.cmd_report))
        self.application.add_handler(CommandHandler("approved", self.cmd_approved))
        self.application.add_handler(CommandHandler("rejected", self.cmd_rejected))
        self.application.add_handler(CommandHandler("missed", self.cmd_missed))
        self.application.add_handler(CallbackQueryHandler(self.handle_callback))

        # Start polling
        logger.info("Starting Telegram bot")
        await self.application.initialize()
        await self.application.start()
        await self.application.updater.start_polling()

    async def stop(self):
        """Stop the bot."""
        if self.application:
            await self.application.updater.stop()
            await self.application.stop()
            await self.application.shutdown()
            logger.info("Telegram bot stopped")

    # ---------- Thread-safe notification methods ----------

    def notify_signal_sync(self, signal: TradingSignal, signal_id: int) -> None:
        """Thread-safe notification. Callable from APScheduler threads or CLI.

        No-op when the bot is not running (standalone CLI scan).
        """
        if not self.application or not self.loop or self.loop.is_closed() or not self.chat_id:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self.notify_signal(signal, signal_id), self.loop
            )
            self._futures.add(fut)
            fut.add_done_callback(self._futures.discard)
        except Exception as e:
            logger.error("Failed to queue Telegram notification", error=str(e))

    def send_plain_message_sync(self, text: str) -> None:
        """Thread-safe generic message sender (startup, resolve summaries)."""
        if not self.application or not self.loop or self.loop.is_closed() or not self.chat_id:
            return

        async def _send():
            await self.application.bot.send_message(chat_id=self.chat_id, text=text)

        try:
            fut = asyncio.run_coroutine_threadsafe(_send(), self.loop)
            self._futures.add(fut)
            fut.add_done_callback(self._futures.discard)
        except Exception as e:
            logger.error("Failed to queue Telegram message", error=str(e))

    async def notify_startup(self):
        """Send daemon-start confirmation."""
        if not self.application or not self.chat_id:
            return
        await self.application.bot.send_message(
            chat_id=self.chat_id,
            text="Trading daemon started\n"
                 "Scan every {} min, resolve every {} min".format(
                     self.config.scan_interval_minutes,
                     self.config.resolve_interval_minutes,
                 ),
        )

    # ---------- Command handlers ----------

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /start command."""
        await update.message.reply_text(
            "Trading Bot\n\n"
            "Commands:\n"
            "/status - account status\n"
            "/signals - pending signals (list)\n"
            "/pending - pending signals with buttons\n"
            "/positions - open positions\n"
            "/report - overall summary\n"
            "/approved - approved/executed signals\n"
            "/rejected - rejected signals with outcomes\n"
            "/missed - missed profitable signals\n\n"
            "You will receive notifications for new signals."
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /status command."""
        try:
            balance = self.exchange.get_account_balance("USDT")
            await update.message.reply_text(
                f"Account Status\n\n"
                f"Wallet: ${balance['wallet_balance']:,.2f} USDT\n"
                f"Available: ${balance['available_balance']:,.2f} USDT\n"
                f"Unrealized: ${balance['unrealized_pnl']:,.2f} USDT"
            )
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

    async def cmd_signals(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /signals command - pending signals list."""
        with get_db() as db:
            signals = (
                db.query(TradeSignal)
                .filter(TradeSignal.status == SignalStatus.PENDING)
                .order_by(TradeSignal.confidence_score.desc())
                .all()
            )

        if not signals:
            await update.message.reply_text("No pending signals.")
            return

        text = f"Pending Signals ({len(signals)}):\n\n"
        for sig in signals:
            emoji = "🟢" if sig.direction == "long" else "🔴"
            text += (
                f"{emoji} #{sig.id} {sig.symbol} {sig.direction.upper()} | {sig.confidence_score:.0f}%\n"
                f"   Entry: ${sig.entry_price:,.4f}\n"
                f"   SL: ${sig.stop_loss:,.4f} | TP: ${sig.take_profit:,.4f}\n"
                f"   R:R 1:{sig.risk_reward_ratio:.1f}\n\n"
            )

        await update.message.reply_text(text)

    async def cmd_pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /pending command - pending signals with approve/reject buttons."""
        with get_db() as db:
            signals = (
                db.query(TradeSignal)
                .filter(TradeSignal.status == SignalStatus.PENDING)
                .order_by(TradeSignal.confidence_score.desc())
                .all()
            )

        if not signals:
            await update.message.reply_text("No pending signals.")
            return

        text = f"Pending Signals ({len(signals)}):\n"
        keyboard_rows = []

        for sig in signals:
            emoji = "🟢" if sig.direction == "long" else "🔴"
            text += (
                f"\n{emoji} #{sig.id} {sig.symbol} {sig.direction.upper()} | {sig.confidence_score:.0f}%\n"
                f"   Entry ${sig.entry_price:,.4f} | SL ${sig.stop_loss:,.4f} | TP ${sig.take_profit:,.4f}"
            )
            keyboard_rows.append([
                InlineKeyboardButton(
                    f"✅ #{sig.id} {sig.symbol}",
                    callback_data=f"approve_{sig.id}",
                ),
                InlineKeyboardButton(
                    f"❌ #{sig.id}",
                    callback_data=f"reject_{sig.id}",
                ),
            ])

        reply_markup = InlineKeyboardMarkup(keyboard_rows)
        await update.message.reply_text(text, reply_markup=reply_markup)

    async def cmd_positions(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /positions command."""
        from binance_bot.core.database import ExecutedTrade, TradeStatus

        with get_db() as db:
            positions = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN)
                .all()
            )

        if not positions:
            await update.message.reply_text("No open positions.")
            return

        text = f"Open Positions ({len(positions)}):\n\n"
        for pos in positions:
            try:
                current = self.exchange.get_ticker_price(pos.symbol)
                if pos.direction == "long":
                    pnl = ((current - pos.entry_price) / pos.entry_price) * 100 * pos.leverage
                else:
                    pnl = ((pos.entry_price - current) / pos.entry_price) * 100 * pos.leverage
            except Exception:
                current = pos.entry_price
                pnl = 0

            emoji = "🟢" if pnl >= 0 else "🔴"
            text += (
                f"{emoji} {pos.symbol} {pos.direction.upper()}\n"
                f"   Entry: ${pos.entry_price:,.2f} | Current: ${current:,.2f}\n"
                f"   P&L: {pnl:+.2f}%\n\n"
            )

        await update.message.reply_text(text)

    async def cmd_report(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /report command - overall summary without per-signal dump."""
        from binance_bot.analyzer.signal_tracker import SignalTracker

        try:
            with get_db() as db:
                counts = dict(
                    db.query(TradeSignal.status, func.count(TradeSignal.id))
                    .group_by(TradeSignal.status)
                    .all()
                )

            status_names = {
                "pending": "Pending",
                "approved": "Approved",
                "executed": "Executed",
                "rejected": "Rejected",
                "expired": "Expired",
                "cancelled": "Cancelled",
            }
            count_lines = " | ".join(
                f"{status_names.get(k, k)}: {v}" for k, v in sorted(counts.items())
            )
            if not count_lines:
                count_lines = "No signals yet"

            tracker = SignalTracker(self.exchange)
            stats = tracker.get_signal_accuracy_stats()

            text = "Overall Report\n\n"
            text += f"{count_lines}\n"

            if stats.get("total", 0) > 0:
                text += (
                    f"\nResolved signals: {stats['total']}\n"
                    f"TP hit: {stats['tp_hit_pct']:.1f}% | "
                    f"SL hit: {stats['sl_hit_pct']:.1f}% | "
                    f"Neutral: {stats['neutral_pct']:.1f}%\n"
                    f"Avg max profit: +{stats['avg_max_profit']:.2f}% | "
                    f"Avg max loss: {stats['avg_max_loss']:.2f}%\n"
                    f"\nMissed: TP {stats['missed_tp']} | SL {stats['missed_sl']}\n"
                    f"Missed profit: +{stats['missed_profit_pct']:.2f}%"
                )
            else:
                text += "\nNo resolved signals yet."

            await update.message.reply_text(text)
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

    async def cmd_approved(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /approved command - approved/executed signals summary."""
        try:
            with get_db() as db:
                signals = (
                    db.query(TradeSignal)
                    .filter(
                        TradeSignal.status.in_(
                            [SignalStatus.APPROVED, SignalStatus.EXECUTED]
                        )
                    )
                    .order_by(TradeSignal.created_at.desc())
                    .limit(10)
                    .all()
                )
                total = (
                    db.query(TradeSignal)
                    .filter(
                        TradeSignal.status.in_(
                            [SignalStatus.APPROVED, SignalStatus.EXECUTED]
                        )
                    )
                    .count()
                )

            if not signals:
                await update.message.reply_text("No approved/executed signals.")
                return

            text = f"Approved/Executed ({total} total, showing {len(signals)}):\n"
            for sig in signals:
                emoji = "🟢" if sig.direction == "long" else "🔴"
                text += f"\n{emoji} #{sig.id} {sig.symbol} {sig.direction.upper()} | {sig.status}\n"
                text += f"   Entry ${sig.entry_price:,.4f}"

                if sig.status == SignalStatus.EXECUTED and sig.executed_trade:
                    pnl = sig.executed_trade.realized_pnl
                    pnl_pct = sig.executed_trade.realized_pnl_percent
                    if pnl is not None:
                        pnl_emoji = "🟢" if pnl >= 0 else "🔴"
                        pct_str = f" ({pnl_pct:+.2f}%)" if pnl_pct is not None else ""
                        text += f" | P&L {pnl_emoji}{pnl:+.2f} USDT{pct_str}"
                    else:
                        text += " | open"

                text += f"\n   SL ${sig.stop_loss:,.4f} | TP ${sig.take_profit:,.4f}\n"

            await update.message.reply_text(text)
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

    async def cmd_rejected(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /rejected command - rejected signals with their outcomes."""
        try:
            with get_db() as db:
                signals = (
                    db.query(TradeSignal)
                    .filter(TradeSignal.status == SignalStatus.REJECTED)
                    .order_by(TradeSignal.created_at.desc())
                    .limit(10)
                    .all()
                )
                total = (
                    db.query(TradeSignal)
                    .filter(TradeSignal.status == SignalStatus.REJECTED)
                    .count()
                )

            if not signals:
                await update.message.reply_text("No rejected signals.")
                return

            text = f"Rejected Signals ({total} total, showing {len(signals)}):\n"
            for sig in signals:
                emoji = "🟢" if sig.direction == "long" else "🔴"
                outcome = sig.outcome.outcome if sig.outcome else "unresolved"
                max_profit = sig.outcome.max_profit_pct if sig.outcome else None

                outcome_str = outcome.upper()
                if outcome_str == "TP_HIT":
                    outcome_emoji = "✅"
                elif outcome_str == "SL_HIT":
                    outcome_emoji = "❌"
                else:
                    outcome_emoji = "⏳"

                profit_str = f" | max {max_profit:+.2f}%" if max_profit is not None else ""
                text += (
                    f"\n{emoji} #{sig.id} {sig.symbol} {sig.direction.upper()} | "
                    f"{outcome_emoji} {outcome_str}{profit_str}\n"
                )

            await update.message.reply_text(text)
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

    async def cmd_missed(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /missed command - missed profitable signals + opportunity cost."""
        from binance_bot.analyzer.signal_tracker import SignalTracker

        try:
            tracker = SignalTracker(self.exchange)
            stats = tracker.get_signal_accuracy_stats()
            missed = tracker.get_missed_signals_report()

            if not missed:
                await update.message.reply_text("No missed profitable signals.")
                return

            text = f"Missed Profitable Signals ({len(missed)}):\n"
            total_profit = 0.0
            for m in missed:
                emoji = "🟢" if m["direction"] == "long" else "🔴"
                text += (
                    f"\n{emoji} #{m['signal_id']} {m['symbol']} {m['direction'].upper()} "
                    f"| conf {m['confidence']:.0f}%\n"
                    f"   Entry ${m['entry']:,.4f} -> TP ${m['tp']:,.4f} "
                    f"| max +{m['max_profit_pct']:.2f}%\n"
                )
                total_profit += m["max_profit_pct"] or 0

            text += f"\nTotal missed profit: +{total_profit:.2f}%"

            await update.message.reply_text(text)
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

    # ---------- Callback handlers ----------

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle button callbacks."""
        query = update.callback_query
        await query.answer()

        data = query.data
        if data.startswith("approve_"):
            signal_id = int(data.split("_")[1])

            # Re-check status first (signal may have been rejected/expired meanwhile)
            with get_db() as db:
                sig = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
                if not sig or sig.status != SignalStatus.PENDING:
                    status = sig.status if sig else "not found"
                    await query.edit_message_text(
                        f"Signal #{signal_id} no longer pending (status: {status})"
                    )
                    return

            # Run sync order placement in executor to not block the event loop
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None, approve_signal_and_trade, signal_id, self.order_manager
            )

            if result.get("success"):
                trade = result.get("trade")
                await query.edit_message_text(
                    f"Trade Executed\n\n"
                    f"Symbol: {trade.symbol}\n"
                    f"Entry: ${trade.entry_price:,.2f}\n"
                    f"Size: {trade.entry_quantity:.6f}"
                )
            else:
                await query.edit_message_text(
                    f"Failed: {result.get('error', 'Unknown')}"
                )

        elif data.startswith("reject_"):
            signal_id = int(data.split("_")[1])
            with get_db() as db:
                signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()
                if signal:
                    signal.status = SignalStatus.REJECTED
                    db.commit()
            await query.edit_message_text(f"Signal #{signal_id} rejected")

    # ---------- Notification methods ----------

    async def notify_signal(self, signal: TradingSignal, signal_id: int):
        """Send signal notification to Telegram with full info and buttons."""
        if not self.application or not self.chat_id:
            return

        emoji = "🟢" if signal.direction == "long" else "🔴"

        text = (
            f"New Signal #{signal_id}\n\n"
            f"{emoji} {signal.symbol} | {signal.direction.upper()}\n"
            f"Confidence: {signal.confidence:.1f}%\n\n"
            f"Entry: ${signal.entry_price:,.4f}\n"
            f"SL: ${signal.stop_loss:,.4f}\n"
            f"TP: ${signal.take_profit:,.4f}\n"
            f"R:R = 1:{signal.risk_reward_ratio:.1f}\n"
        )

        # Context
        if signal.higher_tf_trend:
            text += f"\nHigher TF: {signal.higher_tf_trend}"
        if signal.funding_rate is not None:
            text += f" | Funding: {signal.funding_rate:.4%}"

        ctx = signal.market_context or {}
        if ctx.get("market_structure"):
            text += f"\nStructure: {ctx['market_structure'].upper()}"
            if ctx.get("bos"):
                text += " | BOS"
            if ctx.get("choch"):
                text += " | CHoCH"

        if ctx.get("open_interest"):
            text += f"\nOI: {ctx['open_interest']:,.0f}"

        liq_long = ctx.get("long_liquidation_4h") or 0
        liq_short = ctx.get("short_liquidation_4h") or 0
        if liq_long > 0 or liq_short > 0:
            text += f"\nLiq 4h: Long ${liq_long:,.0f} | Short ${liq_short:,.0f}"

        if getattr(signal, "news_sentiment", None):
            titles = getattr(signal, "news_titles", None) or []
            text += f"\nNews: {signal.news_sentiment}"
            if titles:
                text += f"\n- {titles[0]}"

        keyboard = [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{signal_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject_{signal_id}"),
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
                reply_markup=reply_markup,
            )
            logger.info("Telegram notification sent", signal_id=signal_id)
        except Exception as e:
            logger.error("Failed to send Telegram notification", error=str(e))

    async def notify_position_close(self, symbol: str, pnl: float, exit_price: float):
        """Notify about position closure."""
        if not self.application or not self.chat_id:
            return

        emoji = "🟢" if pnl >= 0 else "🔴"
        text = (
            f"{emoji} Position Closed\n\n"
            f"Symbol: {symbol}\n"
            f"Exit: ${exit_price:,.2f}\n"
            f"P&L: {pnl:+.2f} USDT"
        )

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
            )
        except Exception as e:
            logger.error("Failed to send Telegram notification", error=str(e))


# Singleton instance
_bot_instance: Optional[TradingTelegramBot] = None


def get_telegram_bot() -> Optional[TradingTelegramBot]:
    """Get or create Telegram bot instance."""
    global _bot_instance
    if _bot_instance is None:
        _bot_instance = TradingTelegramBot()
    return _bot_instance
