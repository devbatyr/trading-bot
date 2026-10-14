"""Telegram card for an opened trade, verified up to the point of sending (no token / network)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from test_pipeline_phase0 import _add_signal


def _bot():
    from telegram_bot.bot import TradingTelegramBot

    bot = TradingTelegramBot.__new__(TradingTelegramBot)
    bot.chat_id = "42"
    bot.application = MagicMock()
    bot.application.bot.send_message = AsyncMock()
    return bot


TRADE = {"trade_id": 7, "symbol": "ETHUSDT", "direction": "long", "entry_price": 100.0, "entry_quantity": 1.5,
         "leverage": 3, "stop_loss_price": 98.0, "take_profit_price": 104.0}


def _card(db, news_features):
    from shared.models import TradeSignal

    sid = _add_signal(db)
    with db() as s:
        sig = s.get(TradeSignal, sid)
        sig.news_features, sig.selector_model_version, sig.decision_source = news_features, "stub", "auto"
    bot = _bot()
    asyncio.run(bot.notify_trade_executed({**TRADE, "signal_id": sid}))
    return bot.application.bot.send_message.call_args.kwargs["text"]


def test_card_shows_news_features(db):
    text = _card(db, {"status": "ok", "adverse_event_p": 0.12, "direction_bias": {"top": "bullish"}, "market_regime": {"top": "risk_on"}})
    assert "Открыта сделка #7" in text and "Selector: stub" in text
    assert "adverse p=0.12" in text and "bias bullish" in text and "regime risk_on" in text


def test_card_shows_unavailable_news(db):
    assert "News: unavailable (reduced size)" in _card(db, {"status": "unavailable"})
