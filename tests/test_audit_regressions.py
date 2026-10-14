"""Regression tests for the evolution-plan part I audit items closed in phase 0 (#2, #3, #4, #5, #6, #10)."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest


# ---- #2 expires_at must be end of the *local* trading day, returned as UTC -----------------------------

def test_expiry_is_session_end_in_local_timezone():
    from signal_generator.session import TradingSessionManager

    mgr = TradingSessionManager()
    # 10:00 UTC = 15:00 Almaty; session ends 18:00 Almaty = 13:00 UTC (4h later would be 19:00 Almaty)
    expiry = mgr.calculate_expires_at(datetime(2026, 10, 14, 10, 0, 0))
    assert expiry == datetime(2026, 10, 14, 13, 0, 0)
    assert expiry.tzinfo is None


def test_expiry_after_hours_uses_four_hours():
    from signal_generator.session import TradingSessionManager

    mgr = TradingSessionManager()
    created = datetime(2026, 10, 14, 15, 0, 0)  # 20:00 Almaty, after session end
    assert mgr.calculate_expires_at(created) == created + timedelta(hours=4)


# ---- #3 aware / naive override timestamps must not raise -----------------------------------------------

@pytest.mark.parametrize("until", [
    (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),                       # aware
    (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None).isoformat(),  # naive (UTC)
])
def test_manual_override_accepts_aware_and_naive(monkeypatch, until):
    import signal_generator.session as session
    import shared.session_mode as session_mode

    state = MagicMock()
    state.value = {"mode": "quiet", "source": "manual_api", "override_until": until}
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = state
    ctx = MagicMock()
    ctx.__enter__.return_value = db
    monkeypatch.setattr(session_mode, "get_db", lambda: ctx)

    assert session.TradingSessionManager().get_current_mode() == "quiet"


# ---- #4 trade.closed carries the real signal_id ---------------------------------------------------------

def test_trade_closed_event_has_real_signal_id(monkeypatch):
    import order_executor.consumer as consumer

    returned_signal_id = [42]

    class FakeExecutor:
        def close_position(self, **kwargs):
            return {"trade_id": 7, "signal_id": returned_signal_id[0], "symbol": "BTCUSDT", "exit_price": 1.0,
                    "realized_pnl": 0.5, "realized_pnl_percent": 1.0}

    monkeypatch.setattr(consumer, "OrderExecutor", FakeExecutor)
    mq = MagicMock()
    published = []

    async def publish(key, event):
        published.append(event)

    mq.publish = publish
    asyncio.run(consumer.handle_close_request({"trade_id": 7, "reason": "x"}, mq))
    assert published[0].signal_id == 42

    returned_signal_id[0] = None  # trade without a signal: unknown stays unknown, never a fake 0
    asyncio.run(consumer.handle_close_request({"trade_id": 7, "reason": "x"}, mq))
    assert published[1].signal_id is None


# ---- #5 resolver only emits values of SignalOutcomeStatus ----------------------------------------------

@pytest.mark.parametrize("direction,path", [
    ("long", [(100, 101, 99.9), (101, 102, 100.5)]),     # drift up, no TP/SL
    ("long", [(100, 100.2, 99.9)]),                      # tiny move
    ("short", [(100, 100.1, 98.0), (98, 98.5, 97.0)]),   # drift down
    ("long", [(100, 106, 94)]),                          # both hit
])
def test_resolver_outcomes_are_valid_enum_values(direction, path):
    from shared.models import SignalOutcomeStatus
    from signal_tracker.resolver import SignalResolver

    now = datetime.utcnow()
    klines = [
        {"open_time": int(now.timestamp() * 1000) + i * 900_000, "close_time": int(now.timestamp() * 1000) + (i + 1) * 900_000,
         "open": o, "high": h, "low": l, "close": (h + l) / 2}
        for i, (o, h, l) in enumerate(path)
    ]
    exchange = MagicMock()
    exchange.get_klines.return_value = klines
    signal = MagicMock(id=1, symbol="BTCUSDT", direction=direction, entry_price=100.0, created_at=now - timedelta(seconds=1))
    signal.take_profit, signal.stop_loss = (105.0, 95.0) if direction == "long" else (95.0, 105.0)

    result = SignalResolver(exchange=exchange).resolve_signal(signal)
    assert result.outcome in {s.value for s in SignalOutcomeStatus}


# ---- #6 BTC correlation penalty depends on direction ----------------------------------------------------

def test_btc_correlation_is_directional():
    from signal_generator.filters.correlation import DirectionalBTCCorrelation as C

    assert C.evaluate_adjustment("BTCUSDT", "long", 1.0, "bearish")[0] == 0.0           # BTC never penalises itself
    assert C.evaluate_adjustment("ETHUSDT", "long", 0.9, "bullish")[0] > 0              # with BTC: bonus
    assert C.evaluate_adjustment("ETHUSDT", "long", 0.9, "bearish")[0] < 0              # against BTC: penalty
    assert C.evaluate_adjustment("ETHUSDT", "short", 0.9, "bearish")[0] > 0
    assert C.evaluate_adjustment("ETHUSDT", "short", 0.9, "bullish")[0] < 0


# ---- #10 no new signal while a position / active signal exists -----------------------------------------

def _result(symbol="ETHUSDT"):
    from signal_generator.scanner import AnalysisResult

    return AnalysisResult(
        symbol=symbol, direction="long", confidence=80.0, entry_price=100.0, stop_loss=98.0, take_profit=104.0,
        risk_reward_ratio=2.0, technical_score=70.0, reasoning="t", indicators={},
    )


def _scanner():
    from signal_generator.scanner import MarketScanner

    return MarketScanner(async_exchange=MagicMock(), exchange=MagicMock())


def test_duplicate_blocked_by_pending_approved_and_open_trade(db):
    from shared.models import ExecutedTrade, SignalStatus, TradeSignal, TradeStatus

    scanner = _scanner()
    first = scanner._save_signal(_result())
    assert first is not None
    assert scanner._save_signal(_result()) is None            # pending exists

    with db() as s:
        s.query(TradeSignal).filter(TradeSignal.id == first).update({"status": SignalStatus.APPROVED.value})
    assert scanner._save_signal(_result()) is None            # approved exists

    with db() as s:
        s.query(TradeSignal).filter(TradeSignal.id == first).update({"status": SignalStatus.EXECUTED.value})
        s.add(ExecutedTrade(signal_id=first, symbol="ETHUSDT", direction="long", status=TradeStatus.OPEN.value,
                            entry_price=100.0, entry_quantity=1.0, leverage=3))
    assert scanner._save_signal(_result()) is None            # executed + open position

    assert scanner._save_signal(_result("SOLUSDT")) is not None  # other symbols unaffected
