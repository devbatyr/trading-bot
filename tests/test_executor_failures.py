"""Accepted signals must never be left in APPROVED when no trade is opened."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from test_pipeline_phase0 import FakeMQ, _add_signal


class FakeExecutor:
    """execute_signal outcome is scripted per test."""

    outcome = None  # ("none", failure) | ("raise", exc)

    def __init__(self):
        self.last_failure = None

    def execute_signal(self, signal_id, size_factor=1.0):
        kind, payload = FakeExecutor.outcome
        if kind == "raise":
            raise payload
        self.last_failure = payload
        return None


def _run(monkeypatch, sid, decision_source="auto"):
    import order_executor.consumer as consumer

    monkeypatch.setattr(consumer, "OrderExecutor", FakeExecutor)
    mq = FakeMQ()
    asyncio.run(consumer.handle_signal_selected({"signal_id": sid, "decision_source": decision_source}, mq))
    return mq


def _signal(db, sid):
    from shared.models import TradeSignal

    with db() as s:
        return s.get(TradeSignal, sid)


def _result(symbol="ETHUSDT"):
    from signal_generator.scanner import AnalysisResult

    return AnalysisResult(symbol=symbol, direction="long", confidence=80.0, entry_price=100.0, stop_loss=98.0,
                          take_profit=104.0, risk_reward_ratio=2.0, technical_score=70.0, reasoning="t", indicators={})


def test_risk_manager_rejection_becomes_rejected_with_event(db, monkeypatch):
    sid = _add_signal(db)
    FakeExecutor.outcome = ("none", ("risk_manager", "Asset exposure for ETHUSDT too high"))
    mq = _run(monkeypatch, sid)

    sig = _signal(db, sid)
    assert sig.status == "rejected"
    assert sig.reject_reason == "Asset exposure for ETHUSDT too high"
    assert sig.rejected_at is not None
    key, event = mq.published[0]
    assert key == "signal.rejected"
    assert (event.signal_id, event.rejected_by) == (sid, "risk_manager")


def test_exchange_exception_is_not_left_approved(db, monkeypatch):
    sid = _add_signal(db)
    FakeExecutor.outcome = ("raise", RuntimeError("binance down"))
    mq = _run(monkeypatch, sid)

    sig = _signal(db, sid)
    assert sig.status == "rejected" and sig.reject_reason.startswith("execution_error: binance down")
    assert mq.published[0][1].rejected_by == "execution_error"


def test_executor_reported_error_is_rejected(db, monkeypatch):
    sid = _add_signal(db)
    FakeExecutor.outcome = ("none", ("execution_error", "order failed"))
    _run(monkeypatch, sid)
    assert _signal(db, sid).reject_reason == "execution_error: order failed"


def test_long_reason_is_truncated_to_column_size(db, monkeypatch):
    sid = _add_signal(db)
    FakeExecutor.outcome = ("none", ("risk_manager", "x" * 300))
    _run(monkeypatch, sid)
    assert len(_signal(db, sid).reject_reason) == 100


def test_scanner_can_create_signal_again_after_rejection(db, monkeypatch):
    from signal_generator.scanner import MarketScanner

    scanner = MarketScanner(async_exchange=MagicMock(), exchange=MagicMock())
    first = scanner._save_signal(_result())
    assert first is not None and scanner._save_signal(_result()) is None  # blocked while pending

    FakeExecutor.outcome = ("none", ("risk_manager", "limit"))
    _run(monkeypatch, first)
    assert scanner._save_signal(_result()) is not None  # symbol is free again


def test_rejected_signal_is_not_a_taken_quadrant():
    from shared.feedback import determine_decision_quadrant

    # a refusal that is not a selector decision (paused, risk manager, ...) is neither "taken" nor a missed opportunity
    assert determine_decision_quadrant("rejected", "tp_hit", reject_reason="paused") == "not_decided"
    assert determine_decision_quadrant("rejected", "sl_hit", reject_reason="selector: x") == "correct_rejection"


# ---- /pause (QUIET) stops execution ------------------------------------------------------------------

@pytest.mark.parametrize("decision_source,status", [("auto", "pending"), ("manual_override", "approved")])
def test_quiet_mode_rejects_instead_of_executing(db, monkeypatch, decision_source, status):
    import order_executor.consumer as consumer

    monkeypatch.setattr(consumer, "get_current_mode", lambda: "quiet")
    sid = _add_signal(db, status=status)
    FakeExecutor.outcome = ("raise", AssertionError("executor must not be called while paused"))
    mq = _run(monkeypatch, sid, decision_source)

    sig = _signal(db, sid)
    assert sig.status == "rejected" and sig.reject_reason == "paused"
    key, event = mq.published[0]
    assert key == "signal.rejected" and event.rejected_by == "pause"


def test_quiet_mode_leaves_finished_signals_alone(db, monkeypatch):
    import order_executor.consumer as consumer

    monkeypatch.setattr(consumer, "get_current_mode", lambda: "quiet")
    sid = _add_signal(db, status="executed")
    mq = _run(monkeypatch, sid)
    assert _signal(db, sid).status == "executed" and not mq.published


def test_mode_source_is_system_state(db):
    """order-executor reads the same trading_mode row that /pause writes through api-gateway."""
    import shared.session_mode as sm
    from shared.models import SystemState

    with db() as s:
        s.add(SystemState(key="trading_mode", value={"mode": "quiet", "source": "manual_api", "override_until": None}))
    assert sm.get_current_mode() == "quiet"
