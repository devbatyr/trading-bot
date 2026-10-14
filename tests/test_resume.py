"""/resume removes the manual override instead of forcing ACTIVE forever."""

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient


def _set_override(db, mode="quiet"):
    from shared.models import SystemState

    with db() as s:
        s.add(SystemState(key="trading_mode", value={"mode": mode, "source": "manual_api", "override_until": None}))


def test_next_session_start_is_next_morning_after_hours():
    import shared.session_mode as sm

    tz = ZoneInfo("Asia/Almaty")
    assert sm.next_session_start(datetime(2026, 10, 14, 21, 0, tzinfo=tz)) == datetime(2026, 10, 15, 9, 0, tzinfo=tz)
    assert sm.next_session_start(datetime(2026, 10, 14, 7, 0, tzinfo=tz)) == datetime(2026, 10, 14, 9, 0, tzinfo=tz)


def test_resume_clears_override_and_reports_schedule(db, monkeypatch):
    import api_gateway.routers.mode as mode_router
    import shared.session_mode as sm
    from api_gateway.main import app

    async def noop(**kwargs):
        pass

    monkeypatch.setattr(mode_router, "publish_mode_changed", noop)
    monkeypatch.setattr(sm, "get_auto_mode", lambda now=None: "quiet")  # "now" is outside the session
    _set_override(db, "active")  # the old /resume behaviour: forced ACTIVE forever
    assert sm.get_manual_override() == "active"

    resp = TestClient(app).post("/api/v1/mode/resume")
    body = resp.json()
    assert resp.status_code == 200
    assert body["mode"] == "quiet" and body["source"] == "auto" and body["next_session_start"]
    assert sm.get_manual_override() is None            # override is gone ...
    assert sm.get_current_mode() == "quiet"            # ... schedule decides again


def test_resume_inside_session_reports_active(db, monkeypatch):
    import api_gateway.routers.mode as mode_router
    import shared.session_mode as sm
    from api_gateway.main import app

    async def noop(**kwargs):
        pass

    monkeypatch.setattr(mode_router, "publish_mode_changed", noop)
    monkeypatch.setattr(sm, "get_auto_mode", lambda now=None: "active")
    _set_override(db, "quiet")
    body = TestClient(app).post("/api/v1/mode/resume").json()
    assert body["mode"] == "active" and body["next_session_start"] is None
