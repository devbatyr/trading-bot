"""Telegram bot implementation."""

import asyncio
import os
from typing import Optional
import redis
import httpx
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    TypeHandler,
)

from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.models import (
    TradeSignal,
    SignalStatus,
    ExecutedTrade,
    TradeStatus,
    TraderAction,
    SignalOutcome,
)
from telegram_bot.charts import (
    generate_analytics_chart,
    generate_market_heatmap,
    generate_backtest_chart,
)
from telegram_bot.briefing import MorningBriefingManager

logger = get_logger(__name__)


class TradingTelegramBot:
    """Telegram bot for trading notifications and control."""

    def __init__(self):
        self.config = get_config()
        self.token = self.config.telegram_bot_token
        self.chat_id = self.config.telegram_chat_id or ""
        self.application: Optional[Application] = None
        self.api_base_url = self.config.api_base_url
        self._alert_task: Optional[asyncio.Task] = None

        # Whitelist configuration from environment
        self.allowed_user_ids: set[int] = set()
        allowed_env = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
        if allowed_env:
            for uid in allowed_env.split(","):
                uid = uid.strip()
                if uid.isdigit():
                    self.allowed_user_ids.add(int(uid))

        self.allowed_usernames: set[str] = set()
        allowed_unames = os.getenv("TELEGRAM_ALLOWED_USERNAMES", "")
        if allowed_unames:
            for uname in allowed_unames.split(","):
                uname = uname.strip().lstrip("@").lower()
                if uname:
                    self.allowed_usernames.add(uname)

        if not self.chat_id:
            self._load_chat_id_from_redis()
        else:
            self._save_chat_id_to_redis(self.chat_id)

        if not self.token:
            logger.warning("Telegram bot token not configured")

    def _get_redis(self):
        """Get connected Redis client."""
        try:
            return redis.from_url(self.config.redis_url, decode_responses=True)
        except Exception as e:
            logger.warning("Failed to connect to Redis", error=str(e))
            return None

    def _is_authorized(self, update: Update) -> bool:
        """Check if incoming update is from an authorized user."""
        if not self.allowed_user_ids and not self.allowed_usernames:
            return True

        user = update.effective_user
        if not user:
            return False

        if user.id in self.allowed_user_ids:
            return True

        if user.username and user.username.lower() in self.allowed_usernames:
            self.allowed_user_ids.add(user.id)
            return True

        return False

    async def _auth_filter(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Block any update from unauthorized users."""
        if not self._is_authorized(update):
            user = update.effective_user
            uid = user.id if user else "unknown"
            uname = user.username if user else "unknown"
            logger.warning(
                "Access denied for unauthorized user",
                user_id=uid,
                username=uname,
            )
            if update.callback_query:
                await update.callback_query.answer("⛔ Доступ запрещён.", show_alert=True)
            elif update.effective_message:
                await update.effective_message.reply_text("⛔ Доступ запрещён.")
            raise ApplicationHandlerStop

    def _load_chat_id_from_redis(self):
        try:
            r = redis.from_url(self.config.redis_url, decode_responses=True)
            saved = r.get("telegram:chat_id")
            if saved:
                self.chat_id = saved
                logger.info("Loaded chat_id from Redis", chat_id=saved)
        except Exception as e:
            logger.warning("Failed to load chat_id from Redis", error=str(e))

    def _save_chat_id_to_redis(self, chat_id: str):
        try:
            r = redis.from_url(self.config.redis_url, decode_responses=True)
            r.set("telegram:chat_id", str(chat_id))
            logger.info("Saved chat_id to Redis", chat_id=chat_id)
        except Exception as e:
            logger.warning("Failed to save chat_id to Redis", error=str(e))

    def _ensure_chat_id(self, update: Update):
        """Ensure chat_id is captured and persisted."""
        if update and update.effective_chat:
            cid = str(update.effective_chat.id)
            if self.chat_id != cid:
                self.chat_id = cid
                logger.info("Auto-registered telegram chat_id", chat_id=self.chat_id)
                self._save_chat_id_to_redis(cid)

    async def _handle_any_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Auto-capture chat_id from any incoming update."""
        self._ensure_chat_id(update)

    async def start(self):
        """Start the bot."""
        if not self.token:
            logger.error("Cannot start Telegram bot: no token")
            return

        self.application = Application.builder().token(self.token).build()

        # 1. Enforce access control on ALL incoming updates (group -2)
        self.application.add_handler(TypeHandler(Update, self._auth_filter), group=-2)

        # 2. Capture chat_id on ANY update from authorized user (group -1)
        self.application.add_handler(TypeHandler(Update, self._handle_any_update), group=-1)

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
        self.application.add_handler(CommandHandler("scan", self.cmd_scan))
        self.application.add_handler(CommandHandler("mode", self.cmd_mode))
        self.application.add_handler(CommandHandler("close", self.cmd_close))
        self.application.add_handler(CommandHandler("matrix", self.cmd_matrix))
        self.application.add_handler(CommandHandler("calibrate", self.cmd_calibrate))
        self.application.add_handler(CommandHandler("analytics", self.cmd_analytics))
        self.application.add_handler(CommandHandler("journal", self.cmd_journal))
        self.application.add_handler(CommandHandler("watchlist", self.cmd_watchlist))
        self.application.add_handler(CommandHandler("alert", self.cmd_alert))
        self.application.add_handler(CommandHandler("settings", self.cmd_settings))
        self.application.add_handler(CommandHandler("explain", self.cmd_explain))
        self.application.add_handler(CommandHandler("briefing", self.cmd_briefing))
        self.application.add_handler(CommandHandler("backtest", self.cmd_backtest))
        self.application.add_handler(CallbackQueryHandler(self.handle_callback))

        # Start polling
        logger.info("Starting Telegram bot")
        await self.application.initialize()
        await self._set_menu_commands()
        await self.application.start()
        await self.application.updater.start_polling()

        # Start background price alerts monitor
        self._alert_task = asyncio.create_task(self._price_alert_loop())

    async def stop(self):
        """Stop the bot."""
        if self._alert_task and not self._alert_task.done():
            self._alert_task.cancel()
        if self.application:
            await self.application.updater.stop()
            await self.application.stop()
            await self.application.shutdown()
            logger.info("Telegram bot stopped")

    async def _set_menu_commands(self):
        """Register native Telegram menu commands with descriptions."""
        commands = [
            BotCommand("start", "ℹ️ Справка и список команд"),
            BotCommand("status", "💰 Баланс + режим работы"),
            BotCommand("mode", "🔧 Режим: active / quiet"),
            BotCommand("scan", "🔍 Запустить сканирование рынка"),
            BotCommand("signals", "📡 Ожидающие сигналы (список)"),
            BotCommand("pending", "✅/❌ Сигналы с кнопками App/Reject"),
            BotCommand("positions", "📈 Все открытые позиции"),
            BotCommand("analytics", "📊 График эквити и 30-дневная аналитика"),
            BotCommand("journal", "📓 Журнал действий и закрытых позиций"),
            BotCommand("watchlist", "📋 Приоритетный список монет"),
            BotCommand("alert", "🔔 Ценовые уведомления"),
            BotCommand("settings", "⚙️ Настройки (риск, LLM, пороги)"),
            BotCommand("briefing", "☀️ Утренний дайджест и тепловая карта"),
            BotCommand("backtest", "📉 Бэктест стратегии на истории"),
            BotCommand("report", "📊 Общая сводка и статистика"),
            BotCommand("matrix", "🧩 Матрица решений (True/False Pos)"),
            BotCommand("calibrate", "⚖️ Автокалибровка порогов и весов"),
            BotCommand("approved", "🟢 Исполненные сделки"),
            BotCommand("rejected", "🔴 Отклонённые сигналы"),
            BotCommand("missed", "💔 Упущенная прибыль"),
        ]
        try:
            await self.application.bot.set_my_commands(commands)
            logger.info("Telegram menu commands registered", count=len(commands))
        except Exception as e:
            logger.error("Failed to set menu commands", error=str(e))

    # Command handlers

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /start command."""
        self._ensure_chat_id(update)

        user_name = update.effective_user.first_name if update.effective_user and update.effective_user.first_name else "Trader"
        username_str = f" (@{update.effective_user.username})" if update.effective_user and update.effective_user.username else ""
        await update.message.reply_text(
            f"👋 Привет, {user_name}{username_str}!\n\n"
            "🤖 Trading Bot [Binance Futures — Phase 5 Dashboard v2]\n\n"
            "📊 /analytics — график эквити и 30-дневная статистика\n"
            "📓 /journal — торговый журнал действий и сделок\n"
            "📋 /watchlist — приоритетный список монет для сканера\n"
            "🔔 /alert — постановка ценовых алертов\n"
            "⚙️ /settings — интерактивные настройки риска и фильтров\n"
            "☀️ /briefing — утренний дайджест и тепловая карта рынка\n"
            "📉 /backtest — симуляция стратегии (/backtest BTCUSDT 14)\n"
            "🧠 /explain — детальный разбор причин сигнала (/explain 45)\n\n"
            "💰 /status — баланс аккаунта и режим работы\n"
            "🔍 /scan — запустить сканирование рынка (50 пар)\n"
            "📡 /signals — ожидающие сигналы (список)\n"
            "✅ /pending — сигналы с кнопками Approve/Reject\n"
            "📈 /positions — открытые позиции + кнопка закрытия\n"
            "📊 /report — общая сводка и статистика\n"
            "🧩 /matrix — 4-квадрантная матрица решений и спасённый депозит\n"
            "⚖️ /calibrate — автокалибровка весов и порогов\n"
            "🟢 /approved — исполненные сделки\n"
            "🔴 /rejected — отклонённые сигналы\n"
            "💔 /missed — упущенная прибыль\n"
            "🔧 /mode — режим торговли (active/quiet)\n\n"
            "Новые сигналы приходят автоматически."
        )

    async def cmd_scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /scan command - trigger market scan."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(f"{self.api_base_url}/api/v1/signals/scan")
                data = response.json()

            if data.get("scan_initiated"):
                await update.message.reply_text(
                    "🔍 Scan triggered!\n\n"
                    "Analyzing market now — signals will arrive in Telegram "
                    "if any setups are found."
                )
            else:
                await update.message.reply_text(
                    f"❌ Failed to trigger scan: {data.get('message', 'Unknown')}"
                )
        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /status command."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{self.api_base_url}/api/v1/account/status")
                data = response.json()

            # Fetch current mode
            async with httpx.AsyncClient() as mode_client:
                mode_resp = await mode_client.get(f"{self.api_base_url}/api/v1/mode")
                mode_data = mode_resp.json()

            mode_emoji = "🟢" if mode_data.get("mode") == "active" else "🔇"
            mode_text = f"{mode_emoji} Mode: {mode_data.get('mode', 'active').upper()}"

            await update.message.reply_text(
                f"💰 Account Status\n\n"
                f"Wallet: ${data['wallet_balance']:,.2f} USDT\n"
                f"Available: ${data['available_balance']:,.2f} USDT\n"
                f"Unrealized PnL: ${data['unrealized_pnl']:,.2f} USDT\n\n"
                f"{mode_text}"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_signals(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /signals command."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/signals?status=pending"
                )
                signals = response.json()

            if not signals:
                await update.message.reply_text("No pending signals.")
                return

            text = f"📊 Pending Signals ({len(signals)}):\n\n"
            for sig in signals[:10]:  # Show first 10
                emoji = "🟢" if sig["direction"] == "long" else "🔴"
                text += (
                    f"{emoji} #{sig['id']} {sig['symbol']} {sig['direction'].upper()}\n"
                    f"   Confidence: {sig['confidence_score']:.0f}%\n"
                    f"   Entry: ${sig['entry_price']:,.4f}\n"
                    f"   R:R = 1:{sig['risk_reward_ratio']:.1f}\n\n"
                )

            await update.message.reply_text(text)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /pending command with approve/reject buttons."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/signals?status=pending"
                )
                signals = response.json()

            if not signals:
                await update.message.reply_text("No pending signals.")
                return

            for sig in signals[:5]:  # Show first 5 with buttons
                emoji = "🟢" if sig["direction"] == "long" else "🔴"

                text = (
                    f"{emoji} Signal #{sig['id']}\n"
                    f"{sig['symbol']} {sig['direction'].upper()}\n"
                    f"Confidence: {sig['confidence_score']:.0f}%\n"
                    f"Entry: ${sig['entry_price']:,.4f}\n"
                    f"SL: ${sig['stop_loss']:,.4f}\n"
                    f"TP: ${sig['take_profit']:,.4f}\n"
                    f"R:R = 1:{sig['risk_reward_ratio']:.1f}"
                )

                keyboard = [
                    [
                        InlineKeyboardButton(
                            "✅ Approve",
                            callback_data=f"approve_{sig['id']}"
                        ),
                        InlineKeyboardButton(
                            "❌ Reject",
                            callback_data=f"reject_{sig['id']}"
                        ),
                    ]
                ]
                reply_markup = InlineKeyboardMarkup(keyboard)

                await update.message.reply_text(text, reply_markup=reply_markup)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_positions(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /positions command — all positions in one message + close buttons."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/positions/open"
                )
                positions = response.json()

            if not positions:
                await update.message.reply_text("📈 No open positions.")
                return

            # Build text table
            lines = [f"📈 Open Positions ({len(positions)})\n"]
            lines.append("<pre>")
            lines.append(f"{'#':<4} {'Symbol':<10} {'Dir':<5} {'Entry':>12} {'PnL%':>8}")
            lines.append("-" * 45)

            for pos in positions:
                pnl_pct = pos.get("unrealized_pnl_percent") or 0
                pnl_str = f"{pnl_pct:+.1f}%"
                emoji = "🟢" if pnl_pct >= 0 else "🔴"
                lines.append(
                    f"{pos['id']:<4} {pos['symbol']:<10} {pos['direction'][:1].upper():<5} "
                    f"${pos['entry_price']:>10.2f} {emoji}{pnl_str:>7}"
                )
            lines.append("</pre>")
            lines.append("\n🔒 Нажми кнопку с ID позиции для закрытия:")

            text = "\n".join(lines)
            if len(text) > 4000:
                text = text[:4000] + "\n\n... (truncated)"

            # Build close buttons (3 per row)
            keyboard = []
            row = []
            for pos in positions[:12]:  # max 12 positions with buttons
                row.append(
                    InlineKeyboardButton(
                        f"🔒 #{pos['id']}",
                        callback_data=f"close_{pos['id']}"
                    )
                )
                if len(row) == 3:
                    keyboard.append(row)
                    row = []
            if row:
                keyboard.append(row)

            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(
                text,
                reply_markup=reply_markup,
                parse_mode="HTML"
            )

        except Exception as e:
            logger.error("cmd_positions failed", error=str(e), exc_info=True)
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_close(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /close_<id> or /close <id> command."""
        try:
            # Parse: /close_123  or  /close 123
            args = context.args
            text = update.message.text.strip()

            trade_id = None
            if text.startswith("/close_"):
                trade_id = int(text.split("_", 1)[1])
            elif args and args[0].isdigit():
                trade_id = int(args[0])

            if not trade_id:
                await update.message.reply_text(
                    "Usage: /close_123 or /close 123"
                )
                return

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_base_url}/api/v1/positions/{trade_id}/close"
                )
                result = response.json()

            if result.get("success"):
                await update.message.reply_text(
                    f"🔒 Position #{trade_id} close requested.\n"
                    f"Order-executor will process it."
                )
            else:
                await update.message.reply_text(
                    f"❌ Failed: {result.get('message', 'Unknown error')}"
                )

        except Exception as e:
            logger.error("cmd_close failed", error=str(e), exc_info=True)
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_report(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /report command with decision matrix integration (TASK-4.2)."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{self.api_base_url}/api/v1/stats/summary")
                data = response.json()
                feedback_resp = await client.get(f"{self.api_base_url}/api/v1/learning/feedback")
                feedback_data = feedback_resp.json() if feedback_resp.status_code == 200 else {}

            text = "📊 Trading Report\n\n"

            # Signal counts
            signals = data.get("signals", {})
            text += "Signals:\n"
            for status, count in signals.items():
                text += f"  {status}: {count}\n"

            # Outcomes
            outcomes = data.get("outcomes", {})
            if outcomes.get("total", 0) > 0:
                text += (
                    f"\nResolved: {outcomes['total']}\n"
                    f"  ✅ TP: {outcomes['tp_hit']} ({outcomes['tp_hit_pct']}%)\n"
                    f"  ❌ SL: {outcomes['sl_hit']} ({outcomes['sl_hit_pct']}%)\n"
                    f"  ⚪ Neutral: {outcomes['neutral']} ({outcomes['neutral_pct']}%)\n"
                )

            # Trades
            trades = data.get("trades", {})
            if trades.get("total_closed", 0) > 0:
                pnl_emoji = "🟢" if trades.get("total_pnl", 0) >= 0 else "🔴"
                text += (
                    f"\nTrades:\n"
                    f"  Closed: {trades['total_closed']}\n"
                    f"  Win Rate: {trades['win_rate']}%\n"
                    f"  Total PnL: {pnl_emoji} {trades['total_pnl']:+.2f} USDT\n"
                )

            # Phase 4: Decision Matrix & Saved Capital
            if feedback_data:
                dm = feedback_data.get("decision_matrix", {})
                fi = feedback_data.get("financial_impact", {})
                text += (
                    f"\n🧩 Decision Matrix:\n"
                    f"  🎯 True Positive (TP): {dm.get('true_positives', 0)}\n"
                    f"  🛑 False Positive (SL): {dm.get('false_positives', 0)}\n"
                    f"  🛡️ Correct Rejection: {dm.get('correct_rejections', 0)}\n"
                    f"  💔 Missed Opp: {dm.get('missed_opportunities', 0)}\n"
                    f"  🛡️ Спасённый депозит: +{fi.get('saved_capital_pct', 0):.2f}%\n"
                    f"  ⚡ Чистая альфа: {fi.get('net_decision_alpha_pct', 0):+.2f}%\n"
                )

            await update.message.reply_text(text)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_matrix(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /matrix command — 4-quadrant decision matrix (TASK-4.2)."""
        self._ensure_chat_id(update)
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"{self.api_base_url}/api/v1/learning/feedback")
                data = resp.json()

            m = data.get("decision_matrix", {})
            f = data.get("financial_impact", {})
            w = data.get("winrate_metrics", {})

            alpha_sign = "+" if f.get("net_decision_alpha_pct", 0) >= 0 else ""

            text = (
                "🧩 *Матрица решений трейдера (Decision Matrix)*\n\n"
                f"🎯 *True Positive* (Вход + TP): `{m.get('true_positives', 0)}`\n"
                f"🛑 *False Positive* (Вход + SL): `{m.get('false_positives', 0)}`\n"
                f"🛡️ *Correct Rejection* (Сброс + SL): `{m.get('correct_rejections', 0)}`\n"
                f"💔 *Missed Opportunity* (Сброс + TP): `{m.get('missed_opportunities', 0)}`\n"
                f"⚪ *Neutral*: `{m.get('neutral', 0)}`\n\n"
                f"📊 *Финансовый эффект:*\n"
                f"🛡️ Спасённый капитал: `+{f.get('saved_capital_pct', 0):.2f}%`\n"
                f"💔 Упущенная прибыль: `-{f.get('missed_profit_pct', 0):.2f}%`\n"
                f"⚡ Чистая альфа трейдера: `{alpha_sign}{f.get('net_decision_alpha_pct', 0):.2f}%`\n\n"
                f"📈 Винрейт бота (raw): `{w.get('algo_raw_winrate_pct', 0)}%`\n"
                f"🏆 Винрейт с фильтром трейдера: `{w.get('trader_filtered_winrate_pct', 0)}%`\n"
                f"🎯 Точность отсева (Precision): `{w.get('filter_precision_pct', 0)}%`"
            )
            await update.message.reply_text(text, parse_mode="Markdown")
        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_calibrate(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /calibrate command — trigger or inspect parameter calibration (TASK-4.3)."""
        self._ensure_chat_id(update)
        args = context.args or []
        if args and args[0].lower() == "run":
            try:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(f"{self.api_base_url}/api/v1/learning/calibration/run")
                    data = resp.json()
                adjustments = data.get("adjustments", [])
                if not adjustments:
                    await update.message.reply_text("⚖️ Калибровка выполнена: параметры уже в оптимальном диапазоне.")
                else:
                    text = "⚙️ *Параметры успешно откалиброваны:*\n\n"
                    for adj in adjustments:
                        text += f"• `{adj['parameter']}`: `{adj['old_value']}` ➔ `{adj['new_value']}` ({adj['change_pct']:+.1f}%)\n  _{adj['reason']}_\n"
                    await update.message.reply_text(text, parse_mode="Markdown")
            except Exception as e:
                await update.message.reply_text(f"❌ Ошибка калибровки: {e}")
            return

        try:
            async with httpx.AsyncClient() as client:
                hist_resp = await client.get(f"{self.api_base_url}/api/v1/learning/calibration/history?limit=5")
                hist = hist_resp.json()

            text = "⚖️ *Автокалибровка порогов и весов*\n\n"
            if hist:
                text += "Последние корректировки:\n"
                for h in hist:
                    text += f"• `{h['parameter_name']}`: `{h['old_value']}` ➔ `{h['new_value']}` ({h['change_pct']:+.1f}%)\n  _{h['reason']}_\n"
            else:
                text += "История калибровок пуста (дефолтные параметры активны: min_confidence 77.8%, SL 1.5x ATR).\n"

            text += "\nДля запуска: `/calibrate run`"
            await update.message.reply_text(text, parse_mode="Markdown")
        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    # Phase 5 Commands (TASK-5.4, TASK-5.5)

    async def cmd_analytics(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /analytics command — generate and send 30-day performance charts."""
        self._ensure_chat_id(update)
        msg = await update.message.reply_text("⏳ Генерирую аналитический отчет и графики...")
        try:
            with get_db() as db:
                trades = [
                    {
                        "symbol": t.symbol,
                        "direction": t.direction,
                        "realized_pnl": t.realized_pnl or 0.0,
                        "realized_pnl_percent": t.realized_pnl_percent or 0.0,
                        "opened_at": t.opened_at,
                        "closed_at": t.closed_at,
                        "tp_hit": t.take_profit_triggered,
                        "sl_hit": t.stop_loss_triggered,
                    }
                    for t in db.query(ExecutedTrade).all()
                ]
                outcomes = [
                    {
                        "symbol": o.signal.symbol if o.signal else "UNKNOWN",
                        "pnl_pct": o.max_profit_pct if "tp" in str(o.outcome).lower() else (o.max_loss_pct or 0.0),
                        "outcome": o.outcome,
                        "resolved_at": o.resolved_at,
                    }
                    for o in db.query(SignalOutcome).all()
                ]

            chart_bytes = generate_analytics_chart(trades, outcomes)

            total_events = len(trades) + len(outcomes)
            total_pnl = sum(t["realized_pnl"] for t in trades)
            tp_wins = sum(1 for t in trades if t["realized_pnl"] > 0) + sum(1 for o in outcomes if "tp" in str(o["outcome"]).lower())
            winrate = (tp_wins / total_events * 100) if total_events > 0 else 0.0

            caption = (
                "📊 *Торговая аналитика и Equity Curve (Dashboard v2)*\n\n"
                f"• Всего сделок/исходов: `{total_events}`\n"
                f"• Винрейт: `{winrate:.1f}%`\n"
                f"• Накопленный PnL: `{total_pnl:+.2f} USDT`\n"
                "• График эквити, доходность по активам и соотношение исходов сформированы."
            )
            try:
                await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=msg.message_id)
            except Exception:
                pass
            await update.message.reply_photo(photo=chart_bytes, caption=caption, parse_mode="Markdown")
        except Exception as e:
            logger.error("Failed to generate analytics", error=str(e))
            await update.message.reply_text(f"❌ Ошибка генерации аналитики: {e}")

    async def cmd_journal(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /journal command — recent actions and trades in current session."""
        self._ensure_chat_id(update)
        try:
            with get_db() as db:
                actions = (
                    db.query(TraderAction)
                    .order_by(TraderAction.created_at.desc())
                    .limit(10)
                    .all()
                )
                recent_trades = (
                    db.query(ExecutedTrade)
                    .order_by(ExecutedTrade.opened_at.desc())
                    .limit(5)
                    .all()
                )

            if not actions and not recent_trades:
                await update.message.reply_text("📓 Журнал сессии пуст. Торговые действия еще не зафиксированы.")
                return

            text = "📓 *Торговый журнал (Journal — текущая сессия)*\n\n"
            if actions:
                text += "*Действия трейдера:*\n"
                for a in actions:
                    t_str = a.created_at.strftime("%H:%M") if a.created_at else "--:--"
                    action_icon = "✅ ВХОД" if "approve" in a.action_type.lower() else ("❌ СБРОС" if "reject" in a.action_type.lower() else "🔒 ЗАКРЫТИЕ")
                    reason = f" _{a.reject_reason or a.close_reason}_" if (a.reject_reason or a.close_reason) else ""
                    text += f"• `{t_str}` | {action_icon} Signal #{a.signal_id or '-'}{reason}\n"
                text += "\n"

            if recent_trades:
                text += "*Последние позиции:*\n"
                for tr in recent_trades:
                    emoji = "🟢" if tr.direction == "long" else "🔴"
                    pnl_str = f"{tr.realized_pnl:+.2f} USDT" if tr.realized_pnl is not None else "в процессе"
                    status_icon = "🔓" if tr.status == "open" else "🔒"
                    text += f"• {status_icon} {emoji} *{tr.symbol}* ({tr.direction.upper()}) | PnL: `{pnl_str}`\n"

            await update.message.reply_text(text, parse_mode="Markdown")
        except Exception as e:
            logger.error("Failed to fetch journal", error=str(e))
            await update.message.reply_text(f"❌ Ошибка загрузки журнала: {e}")

    async def cmd_watchlist(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /watchlist [add|remove SYMBOL] command."""
        self._ensure_chat_id(update)
        r = self._get_redis()
        key = "trading:watchlist:set"
        args = context.args or []

        if not args:
            items = list(r.smembers(key)) if r else []
            if not items:
                items = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
            items.sort()
            text = "📋 *Приоритетный Watchlist сканера:*\n\n"
            for sym in items:
                text += f"• `{sym}`\n"
            text += "\n_Управление:_ `/watchlist add SOLUSDT` или `/watchlist remove SOLUSDT`"
            await update.message.reply_text(text, parse_mode="Markdown")
            return

        action = args[0].lower()
        if action in ("add", "+") and len(args) > 1:
            sym = args[1].upper()
            if not sym.endswith("USDT"):
                sym += "USDT"
            if r:
                r.sadd(key, sym)
            await update.message.reply_text(f"✅ Инструмент `{sym}` добавлен в приоритетный Watchlist!", parse_mode="Markdown")
        elif action in ("remove", "del", "rm", "-") and len(args) > 1:
            sym = args[1].upper()
            if not sym.endswith("USDT"):
                sym += "USDT"
            if r:
                r.srem(key, sym)
            await update.message.reply_text(f"🗑️ Инструмент `{sym}` удален из Watchlist.", parse_mode="Markdown")
        else:
            await update.message.reply_text("ℹ️ Использование: `/watchlist [add|remove] SYMBOL`", parse_mode="Markdown")

    async def cmd_alert(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /alert [SYMBOL PRICE | list | clear] command."""
        self._ensure_chat_id(update)
        r = self._get_redis()
        key = "trading:price_alerts"
        args = context.args or []

        if not args or args[0].lower() == "list":
            alerts = r.hgetall(key) if r else {}
            if not alerts:
                await update.message.reply_text("🔔 Активных ценовых алертов нет.\n_Поставить:_ `/alert BTCUSDT 68000`", parse_mode="Markdown")
                return
            text = "🔔 *Активные ценовые алерты:*\n\n"
            for sym, price in sorted(alerts.items()):
                text += f"• `{sym}`: `${float(price):,.2f}`\n"
            text += "\n_Удалить:_ `/alert del SYMBOL` или `/alert clear`"
            await update.message.reply_text(text, parse_mode="Markdown")
            return

        if args[0].lower() == "clear":
            if r:
                r.delete(key)
            await update.message.reply_text("🧹 Все ценовые алерты очищены.")
            return

        if args[0].lower() in ("del", "rm", "remove") and len(args) > 1:
            sym = args[1].upper()
            if not sym.endswith("USDT"):
                sym += "USDT"
            if r:
                r.hdel(key, sym)
            await update.message.reply_text(f"🗑️ Алерт по `{sym}` удален.", parse_mode="Markdown")
            return

        sym = args[0].upper()
        if not sym.endswith("USDT"):
            sym += "USDT"
        if len(args) < 2:
            await update.message.reply_text("ℹ️ Использование: `/alert SYMBOL PRICE` (например: `/alert SOLUSDT 150`)")
            return

        try:
            price = float(args[1].replace(",", "."))
            if r:
                r.hset(key, sym, str(price))
            await update.message.reply_text(f"🔔 Алерт установлен: уведомить, когда `{sym}` достигнет `${price:,.2f}`", parse_mode="Markdown")
        except ValueError:
            await update.message.reply_text("❌ Некорректная цена. Пример: `/alert ETHUSDT 3500`")

    def _get_setting(self, name: str, default: str) -> str:
        r = self._get_redis()
        if r:
            val = r.get(f"trading:settings:{name}")
            if val:
                return val
        return default

    def _set_setting(self, name: str, value: str) -> None:
        r = self._get_redis()
        if r:
            r.set(f"trading:settings:{name}", value)

    def _build_settings_markup(self) -> InlineKeyboardMarkup:
        risk = self._get_setting("risk_pct", "2")
        llm = self._get_setting("llm_enabled", "true")
        grade = self._get_setting("min_grade", "A+B")
        conf = self._get_setting("min_conf", "77.8")

        def c(val, current):
            return f"✅ {val}" if str(val) == str(current) else str(val)

        keyboard = [
            [
                InlineKeyboardButton(c("1%", risk), callback_data="set:risk_pct:1"),
                InlineKeyboardButton(c("2%", risk), callback_data="set:risk_pct:2"),
                InlineKeyboardButton(c("3%", risk), callback_data="set:risk_pct:3"),
            ],
            [
                InlineKeyboardButton(f"{'✅ ' if llm == 'true' else ''}LLM Вкл 🟢", callback_data="set:llm_enabled:true"),
                InlineKeyboardButton(f"{'✅ ' if llm == 'false' else ''}LLM Выкл 🔴", callback_data="set:llm_enabled:false"),
            ],
            [
                InlineKeyboardButton(c("A only", grade), callback_data="set:min_grade:A only"),
                InlineKeyboardButton(c("A + B", grade), callback_data="set:min_grade:A+B"),
            ],
            [
                InlineKeyboardButton(c("75%", conf), callback_data="set:min_conf:75"),
                InlineKeyboardButton(c("77.8%", conf), callback_data="set:min_conf:77.8"),
                InlineKeyboardButton(c("80%", conf), callback_data="set:min_conf:80"),
            ],
        ]
        return InlineKeyboardMarkup(keyboard)

    async def cmd_settings(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /settings command — interactive inline configuration."""
        self._ensure_chat_id(update)
        markup = self._build_settings_markup()
        text = (
            "⚙️ *Настройки торговой платформы (Dashboard v2)*\n\n"
            "• *Риск на сделку:* % депозита на стоп-лосс\n"
            "• *LLM Фильтр:* AI анализ и скоринг сигналов\n"
            "• *Минимальный грейд:* фильтрация по качеству сетапа\n"
            "• *Порог уверенности:* отсечение слабого технического скора\n\n"
            "_Нажмите на кнопку для моментального переключения:_"
        )
        await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")

    async def cmd_explain(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /explain {signal_id} command — in-depth signal breakdown."""
        self._ensure_chat_id(update)
        args = context.args or []
        sig_id_str = ""
        if args and args[0].isdigit():
            sig_id_str = args[0]
        elif update.message and update.message.text:
            txt = update.message.text.strip()
            if "_" in txt:
                parts = txt.split("_")
                if len(parts) > 1 and parts[1].isdigit():
                    sig_id_str = parts[1]

        if not sig_id_str:
            await update.message.reply_text("ℹ️ Использование: `/explain <signal_id>` (например `/explain 45`)", parse_mode="Markdown")
            return

        sig_id = int(sig_id_str)
        with get_db() as db:
            sig = db.query(TradeSignal).filter(TradeSignal.id == sig_id).first()

        if not sig:
            await update.message.reply_text(f"❌ Сигнал #{sig_id} не найден в базе данных.")
            return

        indicators = sig.indicators or {}
        confluences = sig.confluences or []
        conf = sig.confidence_score or 0.0
        prob = f"{sig.trader_approval_prob * 100:.1f}%" if sig.trader_approval_prob else "N/A"
        grade = sig.llm_grade or "B"
        reasoning = sig.llm_reasoning or "Сетап сформирован на основе конфлуенции тренда и моментума."

        text = (
            f"🧠 *Детальный разбор сигнала #{sig.id} ({sig.symbol} {sig.direction.upper()})*\n\n"
            f"🎯 *Геометрия ордера:*\n"
            f"• Вход: `${sig.entry_price:,.4f}`\n"
            f"• Stop Loss: `${sig.stop_loss:,.4f}`\n"
            f"• Take Profit: `${sig.take_profit:,.4f}` (R:R `{sig.risk_reward_ratio:.2f}`)\n\n"
            f"📊 *Индикаторы и конфлуенции:*\n"
            f"• RSI: `{indicators.get('rsi', 'N/A')}` | MACD: `{indicators.get('macd', 'N/A')}`\n"
            f"• Higher TF Trend: `{sig.higher_tf_trend or 'N/A'}`\n"
            f"• Конфлуенции: `{', '.join(confluences) if confluences else 'Trend alignment'}`\n"
            f"• Скор уверенности: `{conf:.1f}%`\n"
            f"• Одобрение трейдера (ML): `{prob}`\n\n"
            f"🤖 *Вердикт LLM (Грейд {grade}):*\n"
            f"_{reasoning}_\n\n"
            f"💡 *Стратегия сопровождения:* Частичный TP1 50% на 1:1 R:R, перенос SL в безубыток (Breakeven), TP2 30% на 1:2 R:R, трейлинг runner 20%."
        )
        await update.message.reply_text(text, parse_mode="Markdown")

    async def cmd_briefing(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /briefing command — generate and send morning briefing immediately."""
        self._ensure_chat_id(update)
        msg = await update.message.reply_text("☀️ Формирую утренний дайджест и тепловую карту рынка...")
        try:
            mgr = MorningBriefingManager()
            heatmap_png, report_text = await mgr.build_briefing_payload()

            try:
                await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=msg.message_id)
            except Exception:
                pass
            await update.message.reply_photo(photo=heatmap_png, caption="🔥 *Тепловая карта рынка (топ-30 криптовалют)*", parse_mode="Markdown")
            await update.message.reply_text(report_text, parse_mode="Markdown")
        except Exception as e:
            logger.error("Failed to generate briefing", error=str(e))
            await update.message.reply_text(f"❌ Ошибка генерации брифинга: {e}")

    async def cmd_backtest(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /backtest [SYMBOL] [days] command."""
        self._ensure_chat_id(update)
        args = context.args or []
        symbol = (args[0].upper() if len(args) > 0 else "BTCUSDT")
        if not symbol.endswith("USDT"):
            symbol += "USDT"
        days = int(args[1]) if len(args) > 1 and args[1].isdigit() else 14

        msg = await update.message.reply_text(f"⏳ Запуск бэктеста для {symbol} за {days} дн. на исторических свечах...")
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(
                    f"{self.api_base_url}/api/v1/stats/backtest",
                    json={"symbol": symbol, "days": days, "timeframe": "15m"},
                )
                data = resp.json()

            if "error" in data:
                await update.message.reply_text(f"❌ Ошибка бэктеста: {data['error']}")
                return

            equity_curve = data.get("equity_curve", [])
            chart_png = generate_backtest_chart(equity_curve, symbol)

            pnl_sign = "+" if data.get("total_return_pct", 0) >= 0 else ""
            text = (
                f"📊 *Результаты бэктеста: {symbol} ({days} дней)*\n\n"
                f"• Всего сделок: `{data.get('total_trades', 0)}` "
                f"(Win: `{data.get('winning_trades', 0)}`, Loss: `{data.get('losing_trades', 0)}`)\n"
                f"• Винрейт: `{data.get('win_rate_pct', 0):.1f}%`\n"
                f"• Профит-фактор: `{data.get('profit_factor', 0):.2f}`\n"
                f"• Макс. просадка (Drawdown): `{data.get('max_drawdown_pct', 0):.2f}%`\n"
                f"• Коэффициент Шарпа: `{data.get('sharpe_ratio', 0):.2f}`\n"
                f"• Чистая доходность: `{pnl_sign}{data.get('total_return_pct', 0):.2f}%` "
                f"({pnl_sign}${data.get('total_net_pnl_usd', 0):.2f})\n"
                f"• Комиссии биржи: `${data.get('total_fees_paid', 0):.2f}`"
            )
            try:
                await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=msg.message_id)
            except Exception:
                pass
            await update.message.reply_photo(photo=chart_png, caption=text, parse_mode="Markdown")
        except Exception as e:
            logger.error("Failed to run backtest via telegram", error=str(e))
            await update.message.reply_text(f"❌ Ошибка запуска бэктеста: {e}")

    async def _price_alert_loop(self):
        """Periodic background task to monitor price alerts."""
        logger.info("Price alert background monitor started")
        while True:
            try:
                await asyncio.sleep(25)
                r = self._get_redis()
                if not r or not self.chat_id or not self.application:
                    continue

                alerts = r.hgetall("trading:price_alerts")
                if not alerts:
                    continue

                async with httpx.AsyncClient(timeout=6.0) as client:
                    resp = await client.get("https://fapi.binance.com/fapi/v1/ticker/price")
                    if resp.status_code != 200:
                        continue
                    prices = {item["symbol"]: float(item["price"]) for item in resp.json()}

                for sym, target_price_str in list(alerts.items()):
                    current_price = prices.get(sym)
                    if not current_price:
                        continue
                    target_price = float(target_price_str)
                    if abs(current_price - target_price) / target_price < 0.006:
                        r.hdel("trading:price_alerts", sym)
                        text = (
                            f"🔔 *ЦЕНОВОЙ АЛЕРТ СРАБОТАЛ!*\n\n"
                            f"Инструмент: *{sym}*\n"
                            f"Текущая цена: `${current_price:,.4f}`\n"
                            f"Целевой уровень: `${target_price:,.4f}`"
                        )
                        await self.application.bot.send_message(
                            chat_id=self.chat_id,
                            text=text,
                            parse_mode="Markdown",
                        )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Error in price alert check loop", error=str(e))

    async def cmd_approved(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /approved command."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/signals?status=executed&limit=10"
                )
                signals = response.json()

            if not signals:
                await update.message.reply_text("No executed signals.")
                return

            text = f"✅ Executed Signals ({len(signals)}):\n\n"
            for sig in signals[:10]:
                emoji = "🟢" if sig["direction"] == "long" else "🔴"
                text += (
                    f"{emoji} #{sig['id']} {sig['symbol']} {sig['direction'].upper()}\n"
                    f"   Entry: ${sig['entry_price']:,.4f}\n"
                )

            await update.message.reply_text(text)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_rejected(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /rejected command."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/signals?status=rejected&limit=10"
                )
                signals = response.json()

            if not signals:
                await update.message.reply_text("No rejected signals.")
                return

            text = f"❌ Rejected Signals ({len(signals)}):\n\n"
            for sig in signals[:10]:
                emoji = "🟢" if sig["direction"] == "long" else "🔴"
                text += (
                    f"{emoji} #{sig['id']} {sig['symbol']} {sig['direction'].upper()}\n"
                )

            await update.message.reply_text(text)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_missed(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /missed command."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_base_url}/api/v1/stats/missed"
                )
                missed = response.json()

            if not missed:
                await update.message.reply_text("No missed profitable signals.")
                return

            total_profit = sum(m.get("max_profit_pct", 0) for m in missed)

            text = f"💔 Missed Profitable Signals ({len(missed)}):\n\n"
            for m in missed[:10]:
                emoji = "🟢" if m["direction"] == "long" else "🔴"
                text += (
                    f"{emoji} #{m['signal_id']} {m['symbol']} {m['direction'].upper()}\n"
                    f"   Max Profit: +{m['max_profit_pct']:.2f}%\n"
                )

            text += f"\nTotal Missed: +{total_profit:.2f}%"

            await update.message.reply_text(text)

        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def cmd_mode(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle /mode command."""
        args = context.args
        if not args:
            # Show current mode
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.get(f"{self.api_base_url}/api/v1/mode")
                    data = response.json()

                mode = data.get("mode", "active")
                source = data.get("source", "auto")
                until = data.get("override_until")

                text = f"🔧 Current Mode: {mode.upper()}\nSource: {source}"
                if until:
                    text += f"\nOverride until: {until}"
                await update.message.reply_text(text)
            except Exception as e:
                await update.message.reply_text(f"❌ Error: {e}")
            return

        new_mode = args[0].lower()
        if new_mode not in ("active", "quiet"):
            await update.message.reply_text("Usage: /mode [active|quiet] [hours]")
            return

        hours = None
        if len(args) > 1:
            try:
                hours = int(args[1])
            except ValueError:
                pass

        until = None
        if hours:
            from datetime import datetime, timedelta
            until = datetime.utcnow() + timedelta(hours=hours)

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_base_url}/api/v1/mode",
                    json={
                        "mode": new_mode,
                        "until": until.isoformat() if until else None,
                    },
                )
                data = response.json()

            if data.get("mode") == new_mode:
                emoji = "🟢" if new_mode == "active" else "🔇"
                await update.message.reply_text(f"{emoji} Mode set to {new_mode.upper()}")
            else:
                await update.message.reply_text("❌ Failed to change mode")
        except Exception as e:
            await update.message.reply_text(f"❌ Error: {e}")

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Handle button callbacks with reason collection."""
        query = update.callback_query
        await query.answer()

        data = query.data
        user = query.from_user
        user_id = user.id if user else None
        username = user.username or (user.first_name if user else "user")

        if data.startswith("approve_"):
            signal_id = int(data.split("_")[1])

            try:
                async with httpx.AsyncClient() as client:
                    response = await client.post(
                        f"{self.api_base_url}/api/v1/signals/{signal_id}/approve",
                        json={
                            "telegram_user_id": user_id,
                            "telegram_username": username,
                        },
                    )
                    result = response.json()

                if result.get("success"):
                    await query.edit_message_text(
                        f"✅ Signal #{signal_id} approved by @{username}!\n"
                        f"Trade execution queued."
                    )
                else:
                    await query.edit_message_text(
                        f"❌ Failed: {result.get('message', 'Unknown error')}"
                    )

            except Exception as e:
                await query.edit_message_text(f"❌ Error: {e}")

        elif data.startswith("reject_"):
            signal_id = int(data.split("_")[1])

            # Present rejection reason keyboard (TASK-2.3)
            keyboard = [
                [
                    InlineKeyboardButton("📊 Слабый сетап", callback_data=f"rr_{signal_id}_weak_setup"),
                    InlineKeyboardButton("↕️ Плохой R:R", callback_data=f"rr_{signal_id}_bad_rr"),
                ],
                [
                    InlineKeyboardButton("🔄 Не то направление", callback_data=f"rr_{signal_id}_wrong_dir"),
                    InlineKeyboardButton("📰 Новости", callback_data=f"rr_{signal_id}_news"),
                ],
                [
                    InlineKeyboardButton("💰 Уже в позиции", callback_data=f"rr_{signal_id}_in_position"),
                    InlineKeyboardButton("🤷 Интуиция", callback_data=f"rr_{signal_id}_intuition"),
                ],
                [
                    InlineKeyboardButton("⚡ Без причины", callback_data=f"rr_{signal_id}_none"),
                    InlineKeyboardButton("↩️ Отмена", callback_data=f"can_rej_{signal_id}"),
                ],
            ]
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))

        elif data.startswith("rr_"):
            parts = data.split("_", 2)
            signal_id = int(parts[1])
            reason = parts[2]

            reason_labels = {
                "weak_setup": "📊 Слабый сетап",
                "bad_rr": "↕️ Плохой R:R",
                "wrong_dir": "🔄 Не то направление",
                "news": "📰 Новости",
                "in_position": "💰 Уже в позиции",
                "intuition": "🤷 Интуиция",
                "none": "⚡ Без причины",
            }
            reason_label = reason_labels.get(reason, reason)

            try:
                async with httpx.AsyncClient() as client:
                    response = await client.post(
                        f"{self.api_base_url}/api/v1/signals/{signal_id}/reject",
                        json={
                            "reject_reason": reason,
                            "telegram_user_id": user_id,
                            "telegram_username": username,
                        },
                    )
                    result = response.json()

                if result.get("success"):
                    await query.edit_message_text(
                        f"❌ Signal #{signal_id} rejected by @{username}\n"
                        f"Причина: {reason_label}"
                    )
                else:
                    await query.edit_message_text(
                        f"❌ Failed: {result.get('message', 'Unknown error')}"
                    )

            except Exception as e:
                await query.edit_message_text(f"❌ Error: {e}")

        elif data.startswith("can_rej_"):
            signal_id = int(data.split("_")[2])
            keyboard = [
                [
                    InlineKeyboardButton("✅ Approve", callback_data=f"approve_{signal_id}"),
                    InlineKeyboardButton("❌ Reject", callback_data=f"reject_{signal_id}"),
                ]
            ]
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))

        elif data.startswith("close_"):
            trade_id = int(data.split("_")[1])

            # Present close reason keyboard (TASK-2.3)
            keyboard = [
                [
                    InlineKeyboardButton("💰 Фиксация профита", callback_data=f"cr_{trade_id}_take_profit"),
                    InlineKeyboardButton("🛡️ Сокращение риска", callback_data=f"cr_{trade_id}_cut_risk"),
                ],
                [
                    InlineKeyboardButton("📰 Новости", callback_data=f"cr_{trade_id}_news"),
                    InlineKeyboardButton("😰 Движение против", callback_data=f"cr_{trade_id}_adverse_move"),
                ],
                [
                    InlineKeyboardButton("⚡ Быстрое закрытие", callback_data=f"cr_{trade_id}_quick_close"),
                ],
            ]
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))

        elif data.startswith("cr_"):
            parts = data.split("_", 2)
            trade_id = int(parts[1])
            reason = parts[2]

            reason_labels = {
                "take_profit": "💰 Фиксация профита",
                "cut_risk": "🛡️ Сокращение риска",
                "news": "📰 Новости",
                "adverse_move": "😰 Движение против",
                "quick_close": "⚡ Быстрое закрытие",
            }
            reason_label = reason_labels.get(reason, reason)

            try:
                async with httpx.AsyncClient() as client:
                    response = await client.post(
                        f"{self.api_base_url}/api/v1/positions/{trade_id}/close",
                        json={
                            "reason": reason,
                            "telegram_user_id": user_id,
                            "telegram_username": username,
                        },
                    )
                    result = response.json()

                if result.get("success"):
                    text = f"🔒 Close requested for position #{trade_id} by @{username}\n"
                    text += f"Причина: {reason_label}\n\n"
                    text += f"{result.get('message', 'order-executor will process')}"
                    await query.edit_message_text(text)
                else:
                    await query.edit_message_text(
                        f"❌ Failed: {result.get('message', 'Unknown error')}"
                    )

            except Exception as e:
                await query.edit_message_text(f"❌ Error: {e}")

        elif data.startswith("set:"):
            # Settings callback: set:risk_pct:1, set:llm_enabled:true, etc.
            parts = data.split(":", 2)
            setting_key = parts[1]
            setting_val = parts[2]
            self._set_setting(setting_key, setting_val)
            new_markup = self._build_settings_markup()
            try:
                await query.edit_message_reply_markup(reply_markup=new_markup)
            except Exception:
                pass
            await query.answer(f"Сохранено: {setting_key} = {setting_val}")

    # Notification methods

    async def notify_signal(self, signal_data: dict):
        """Send signal notification with LLM grading and analysis."""
        # Filter out signals below dynamic confidence threshold and min grade (TASK-5.5)
        min_conf_str = self._get_setting("min_conf", os.getenv("MIN_CONFIDENCE", "77.8"))
        try:
            min_conf = float(min_conf_str)
        except ValueError:
            min_conf = 77.8

        confidence = float(signal_data.get("confidence", 0.0))
        if confidence < min_conf:
            logger.info(
                "Skipping signal notification below confidence threshold",
                signal_id=signal_data.get("signal_id"),
                confidence=confidence,
                min_confidence=min_conf,
            )
            return

        min_grade = self._get_setting("min_grade", "A+B")
        sig_grade = signal_data.get("llm_grade")
        if min_grade == "A only" and sig_grade and sig_grade != "A":
            logger.info("Skipping signal: grade below A-only filter", signal_id=signal_data.get("signal_id"), grade=sig_grade)
            return

        if not self.chat_id:
            self._load_chat_id_from_redis()

        if not self.application or not self.chat_id:
            logger.warning("Cannot notify signal: no chat_id registered yet", signal_id=signal_data.get("signal_id"))
            return

        direction_emoji = "🟢" if signal_data["direction"] == "long" else "🔴"
        grade = signal_data.get("llm_grade")
        llm_analysis = signal_data.get("llm_analysis") or {}
        bypassed = signal_data.get("llm_bypassed", False)

        grade_badges = {
            "A": "🟢 Grade A (Сильный сетап)",
            "B": "🟡 Grade B (Умеренный сетап)",
            "C": "🔴 Grade C (Слабый/рискованный)",
        }

        header = f"🚨 New Signal #{signal_data['signal_id']}"
        if grade and grade in grade_badges:
            score = llm_analysis.get("quality_score")
            rec = llm_analysis.get("recommendation", "")
            score_str = f" | Скор: {score}/10 [{rec}]" if score else ""
            header += f"\n🏆 {grade_badges[grade]}{score_str}"
        elif bypassed:
            header += "\n⚠️ LLM offline / timeout — Raw Signal"

        text = (
            f"{header}\n\n"
            f"{direction_emoji} {signal_data['symbol']} | {signal_data['direction'].upper()}\n"
            f"Confidence: {signal_data['confidence']:.1f}%\n\n"
            f"Entry: ${signal_data['entry_price']:,.4f}\n"
            f"SL: ${signal_data['stop_loss']:,.4f}\n"
            f"TP: ${signal_data['take_profit']:,.4f}\n"
            f"R:R = 1:{signal_data['risk_reward_ratio']:.1f}\n"
        )

        if signal_data.get("higher_tf_trend"):
            text += f"Higher TF: {signal_data['higher_tf_trend']}\n"

        if signal_data.get("funding_rate") is not None:
            text += f"Funding: {signal_data['funding_rate']:.4%}\n"

        trader_prob = signal_data.get("trader_approval_prob")
        if trader_prob is not None:
            text += f"🎯 Одобрение трейдера: {trader_prob * 100:.0f}%\n"

        if llm_analysis and not bypassed:
            reasoning = llm_analysis.get("reasoning")
            risks = llm_analysis.get("risks", [])
            tags = llm_analysis.get("tags", [])
            adj_sl = llm_analysis.get("adjusted_sl")
            adj_tp = llm_analysis.get("adjusted_tp")

            text += "\n🧠 Анализ LLM (Qwen 3.5):\n"
            if reasoning:
                text += f"💬 {reasoning}\n"
            if risks:
                text += f"⚠️ Риски: {'; '.join(risks[:2])}\n"
            if adj_sl or adj_tp:
                adj_text = []
                if adj_sl:
                    adj_text.append(f"SL: ${adj_sl:,.4f}")
                if adj_tp:
                    adj_text.append(f"TP: ${adj_tp:,.4f}")
                text += f"💡 Коррекция: {', '.join(adj_text)}\n"
            if tags:
                text += f"🏷️ {' '.join(f'#{t}' for t in tags[:4])}\n"

        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ Approve",
                    callback_data=f"approve_{signal_data['signal_id']}"
                ),
                InlineKeyboardButton(
                    "❌ Reject",
                    callback_data=f"reject_{signal_data['signal_id']}"
                ),
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
                reply_markup=reply_markup,
            )
        except Exception as e:
            logger.error("Failed to send notification", error=str(e))

    async def notify_trade_executed(self, trade_data: dict):
        """Notify about executed trade."""
        if not self.chat_id:
            self._load_chat_id_from_redis()

        if not self.application or not self.chat_id:
            logger.warning("Cannot notify trade executed: no chat_id registered yet", trade_id=trade_data.get("trade_id"))
            return

        text = (
            f"✅ Trade Executed\n\n"
            f"Symbol: {trade_data['symbol']}\n"
            f"Direction: {trade_data['direction'].upper()}\n"
            f"Entry: ${trade_data['entry_price']:,.2f}\n"
            f"Size: {trade_data['entry_quantity']:.6f}\n"
            f"Leverage: {trade_data['leverage']}x"
        )

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
            )
        except Exception as e:
            logger.error("Failed to send notification", error=str(e))

    async def notify_signals_resolved(self, data: dict):
        """Notify about resolved signals batch."""
        if not self.application or not self.chat_id:
            return

        text = (
            f"📊 Signals Resolved\n\n"
            f"Total: {data['resolved_count']}\n"
            f"✅ TP Hit: {data['tp_hit']}\n"
            f"❌ SL Hit: {data['sl_hit']}\n"
            f"⚪ Neutral: {data['neutral']}"
        )

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
            )
        except Exception as e:
            logger.error("Failed to send notification", error=str(e))

    async def notify_morning_briefing(self, data: dict):
        """Send morning briefing notification with market heatmap and macro plan (TASK-5.4)."""
        if not self.application or not self.chat_id:
            return

        try:
            mgr = MorningBriefingManager()
            heatmap_png, text = await mgr.build_briefing_payload()

            await self.application.bot.send_photo(
                chat_id=self.chat_id,
                photo=heatmap_png,
                caption="🔥 *Тепловая карта рынка (топ-30 криптовалют)*",
                parse_mode="Markdown",
            )
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
                parse_mode="Markdown",
            )
            logger.info("Morning briefing v2 delivered successfully")
            return
        except Exception as e:
            logger.warning("Morning briefing v2 generator failed, using legacy payload", error=str(e))

        # Legacy fallback
        btc_open = data.get("btc_price_open", 0)
        btc_close = data.get("btc_price_close", 0)
        btc_change = data.get("btc_change_pct", 0)
        change_emoji = "🟢" if btc_change >= 0 else "🔴"

        text = (
            f"☀️ Morning Briefing\n\n"
            f"📈 BTC: ${btc_open:,.0f} → ${btc_close:,.0f} "
            f"({change_emoji} {btc_change:+.2f}%)\n\n"
        )
        movers = data.get("top_movers", [])
        if movers:
            text += "🔥 Top Movers:\n"
            for m in movers:
                emoji = "🟢" if m["price_change_pct"] >= 0 else "🔴"
                text += f"  {emoji} {m['symbol']}: {m['price_change_pct']:+.2f}%\n"
            text += "\n"

        text += "Good luck today! 🍀"
        try:
            await self.application.bot.send_message(chat_id=self.chat_id, text=text)
        except Exception as ex:
            logger.error("Failed to send morning briefing fallback", error=str(ex))
