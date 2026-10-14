"""Phase 0 pipeline: news-filter (pass-through) -> selector (stub) -> executor accept step, manual override gate."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient


class FakeMQ:
    def __init__(self):
        self.published = []

    async def publish(self, key, event):
        self.published.append((key, event))


RAW = {
    "signal_id": 5, "symbol": "ETHUSDT", "direction": "long", "confidence": 80.0, "entry_price": 100.0,
    "stop_loss": 98.0, "take_profit": 104.0, "risk_reward_ratio": 2.0, "scan_id": "scan-1",
}


def _add_signal(db, status="pending", expires_in=3600):
    from shared.models import TradeSignal

    with db() as s:
        sig = TradeSignal(symbol="ETHUSDT", direction="long", status=status, entry_price=100.0, stop_loss=98.0,
                          take_profit=104.0, expires_at=datetime.utcnow() + timedelta(seconds=expires_in))
        s.add(sig)
        s.flush()
        return sig.id


def test_news_filter_passes_through_with_bypass(db):
    from news_filter.consumer import handle_raw_signal

    sid = _add_signal(db)
    mq = FakeMQ()
    asyncio.run(handle_raw_signal({**RAW, "signal_id": sid}, mq))

    key, event = mq.published[0]
    assert key == "signal.scored"
    assert event.news_features == {"status": "unavailable"}
    assert event.news_bypassed is True and event.scan_id == "scan-1"

    from shared.models import TradeSignal
    with db() as s:
        assert s.query(TradeSignal).get(sid).news_features == {"status": "unavailable"}


def test_selector_stub_selects_everything(db):
    from selector.consumer import handle_scored_signal

    sid = _add_signal(db)
    mq = FakeMQ()
    asyncio.run(handle_scored_signal({**RAW, "signal_id": sid, "news_bypassed": True}, mq))

    key, event = mq.published[0]
    assert key == "signal.selected"
    assert (event.decision_source, event.selector_model_version, event.size_factor) == ("auto", "stub", 1.0)

    from shared.models import TradeSignal
    with db() as s:
        sig = s.query(TradeSignal).get(sid)
        assert (sig.decision_source, sig.selector_model_version) == ("auto", "stub")


def test_executor_accepts_pending_once_and_skips_stale(db):
    from order_executor.consumer import _accept_selected_signal
    from shared.models import SignalStatus, TradeSignal

    sid = _add_signal(db)
    assert _accept_selected_signal(sid, "auto") is True
    with db() as s:
        assert s.query(TradeSignal).get(sid).status == SignalStatus.APPROVED.value
    assert _accept_selected_signal(sid, "auto") is False          # redelivery does not re-execute
    assert _accept_selected_signal(sid, "manual_override") is True  # manual path already approved by the API

    expired = _add_signal(db, expires_in=-10)
    assert _accept_selected_signal(expired, "auto") is False
    assert _accept_selected_signal(99999, "auto") is False


def test_manual_override_is_forbidden_by_default(db, monkeypatch):
    from api_gateway.main import app
    from shared.config import get_config

    get_config.cache_clear()
    monkeypatch.delenv("MANUAL_OVERRIDE_ENABLED", raising=False)
    sid = _add_signal(db)
    client = TestClient(app)
    assert client.post(f"/api/v1/signals/{sid}/approve").status_code == 403
    assert client.post(f"/api/v1/signals/{sid}/reject").status_code == 403


def test_manual_override_enabled_marks_decision_source(db, monkeypatch):
    import api_gateway.routers.signals as signals_router
    from api_gateway.main import app
    from shared.config import get_config
    from shared.models import SignalStatus, TradeSignal

    monkeypatch.setenv("MANUAL_OVERRIDE_ENABLED", "true")
    get_config.cache_clear()
    mq = FakeMQ()

    async def fake_selected(signal_id, symbol, direction):
        mq.published.append(("signal.selected", signal_id))

    monkeypatch.setattr(signals_router, "publish_signal_selected_manual", fake_selected)
    sid = _add_signal(db)
    resp = TestClient(app).post(f"/api/v1/signals/{sid}/approve")
    get_config.cache_clear()

    assert resp.status_code == 200
    assert mq.published == [("signal.selected", sid)]
    with db() as s:
        sig = s.query(TradeSignal).get(sid)
        assert sig.decision_source == "manual_override" and sig.status == SignalStatus.APPROVED.value
