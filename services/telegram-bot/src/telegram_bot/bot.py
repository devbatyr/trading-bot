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
from shared.models import TradeSignal, SignalStatus, ExecutedTrade, TradeStatus

logger = get_logger(__name__)


class TradingTelegramBot:
    """Telegram bot for trading notifications and control."""

    def __init__(self):
        self.config = get_config()
        self.token = self.config.telegram_bot_token
        self.chat_id = self.config.telegram_chat_id or ""
        self.application: Optional[Application] = None
        self.api_base_url = self.config.api_base_url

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
        self.application.add_handler(CallbackQueryHandler(self.handle_callback))

        # Start polling
        logger.info("Starting Telegram bot")
        await self.application.initialize()
        await self._set_menu_commands()
        await self.application.start()
        await self.application.updater.start_polling()

    async def stop(self):
        """Stop the bot."""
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
            BotCommand("close", "🔒 Закрыть позицию /close_123"),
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
            "🤖 Trading Bot [Binance Futures — Phase 4 Active]\n\n"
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

    # Notification methods

    async def notify_signal(self, signal_data: dict):
        """Send signal notification with LLM grading and analysis."""
        # Filter out signals below confidence threshold
        min_conf = float(os.getenv("MIN_CONFIDENCE", "77.8"))
        confidence = float(signal_data.get("confidence", 0.0))
        if confidence < min_conf:
            logger.info(
                "Skipping signal notification below confidence threshold",
                signal_id=signal_data.get("signal_id"),
                confidence=confidence,
                min_confidence=min_conf,
            )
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
        """Send morning briefing notification."""
        if not self.application or not self.chat_id:
            return

        btc_open = data.get("btc_price_open", 0)
        btc_close = data.get("btc_price_close", 0)
        btc_change = data.get("btc_change_pct", 0)
        change_emoji = "🟢" if btc_change >= 0 else "🔴"

        text = (
            f"☀️ Morning Briefing\n\n"
            f"📈 BTC: ${btc_open:,.0f} → ${btc_close:,.0f} "
            f"({change_emoji} {btc_change:+.2f}%)\n\n"
        )

        # Top movers
        movers = data.get("top_movers", [])
        if movers:
            text += "🔥 Top Movers:\n"
            for m in movers:
                emoji = "🟢" if m["price_change_pct"] >= 0 else "🔴"
                text += (
                    f"  {emoji} {m['symbol']}: "
                    f"{m['price_change_pct']:+.2f}%\n"
                )
            text += "\n"

        # Funding spikes
        funding = data.get("funding_spikes", [])
        if funding:
            text += "⚡ Funding Spikes:\n"
            for f in funding:
                text += f"  {f['symbol']}: {f['annualized']:.1f}% annualized\n"
            text += "\n"

        # Liquidations
        long_liq = data.get("total_long_liquidations", 0)
        short_liq = data.get("total_short_liquidations", 0)
        if long_liq > 0 or short_liq > 0:
            text += (
                f"💥 Liquidations:\n"
                f"  🔴 Longs: ${long_liq:,.0f}\n"
                f"  🟢 Shorts: ${short_liq:,.0f}\n\n"
            )

        # Structure notes
        notes = data.get("structure_notes", [])
        if notes:
            text += "📐 Market Structure:\n"
            for note in notes:
                text += f"  • {note}\n"
            text += "\n"

        # Potential setups
        setups = data.get("potential_setups", [])
        if setups:
            text += "🎯 Potential Setups:\n"
            for s in setups:
                emoji = "🟢" if s["direction"] == "long" else "🔴"
                text += f"  {emoji} {s['symbol']} {s['direction'].upper()}: {s['reason']}\n"
            text += "\n"

        text += "Good luck today! 🍀"

        try:
            await self.application.bot.send_message(
                chat_id=self.chat_id,
                text=text,
            )
        except Exception as e:
            logger.error("Failed to send morning briefing", error=str(e))
