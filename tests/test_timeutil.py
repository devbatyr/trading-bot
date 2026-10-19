"""DB datetimes (timestamptz -> aware) must be usable with naive utcnow() arithmetic."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def test_to_naive_utc():
    from shared.timeutil import to_naive_utc

    assert to_naive_utc(None) is None
    naive = datetime(2026, 10, 14, 12, 0)
    assert to_naive_utc(naive) == naive
    almaty = datetime(2026, 10, 14, 17, 0, tzinfo=ZoneInfo("Asia/Almaty"))
    assert to_naive_utc(almaty) == naive


def test_to_epoch_seconds_treats_naive_as_utc():
    from shared.timeutil import to_epoch_seconds

    naive = datetime(2026, 10, 14, 12, 0)
    assert to_epoch_seconds(naive) == naive.replace(tzinfo=timezone.utc).timestamp()
    assert to_epoch_seconds(naive.replace(tzinfo=timezone.utc)) == to_epoch_seconds(naive)


def test_resolver_window_uses_utc_for_aware_signal_ts():
    from unittest.mock import MagicMock
    from signal_tracker.resolver import SignalResolver

    signal_ts = datetime(2026, 10, 14, 12, 0, tzinfo=ZoneInfo("Asia/Almaty"))  # aware, not UTC
    start_ms = int(signal_ts.timestamp() * 1000)
    bars = [{"open_time": start_ms + i * 900_000, "close_time": start_ms + (i + 1) * 900_000 - 1, "open": 100, "high": 100.5,
             "low": 99.5, "close": 100} for i in range(16)]
    ex = MagicMock()
    ex.get_klines.return_value = bars
    sig = MagicMock(id=1, symbol="X", direction="long", entry_price=100.0, take_profit=104.0, stop_loss=98.0,
                    signal_ts=signal_ts, indicators={"atr": 1.0}, card_inputs=None)
    assert SignalResolver(exchange=ex).resolve_signal(sig).outcome == "neutral"
    assert ex.get_klines.call_args.kwargs["start_time"] == start_ms


def test_time_based_exit_math_with_aware_entry_time():
    """position_manager: (now_utc - opened_time) used to raise TypeError for timestamptz values."""
    from shared.timeutil import to_naive_utc, utcnow_naive

    opened = datetime.now(timezone.utc) - timedelta(hours=3)
    assert (utcnow_naive() - to_naive_utc(opened)).total_seconds() >= 3 * 3600 - 5


def test_analytics_chart_accepts_mixed_aware_and_naive():
    from telegram_bot.charts import generate_analytics_chart

    aware = datetime.now(timezone.utc)
    trades = [{"symbol": "ETHUSDT", "realized_pnl_percent": 1.0, "closed_at": aware}]
    outcomes = [{"symbol": "ETHUSDT", "pnl_pct": -0.5, "outcome": "sl_hit", "resolved_at": datetime.utcnow()},
                {"symbol": "SOLUSDT", "pnl_pct": 0.5, "outcome": "tp_hit"}]
    assert generate_analytics_chart(trades, outcomes)


def test_engine_forces_utc_session_on_postgres_only(monkeypatch):
    import shared.database as database
    from shared.config import get_config

    captured = {}

    def fake_create_engine(url, **kwargs):
        captured["url"], captured["args"] = url, kwargs.get("connect_args")
        return object()

    monkeypatch.setattr(database, "create_engine", fake_create_engine)
    monkeypatch.setattr(database, "_engine", None)
    monkeypatch.setattr(get_config(), "database_url", "postgresql://u:p@h/db")
    database.get_engine()
    assert captured["url"].startswith("postgresql+psycopg2://")
    assert captured["args"] == {"options": "-c timezone=UTC"}

    monkeypatch.setattr(database, "_engine", None)
    monkeypatch.setattr(get_config(), "database_url", "sqlite:///x.db")
    database.get_engine()
    assert "options" not in captured["args"]
