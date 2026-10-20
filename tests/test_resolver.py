"""signal-tracker labels every scanner signal (incl. EXECUTED) with R, drift rule is gone, quadrants by decision."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from shared.feedback import determine_decision_quadrant

SIG = datetime(2026, 10, 14, 6, 0)  # naive UTC, as stored
SIG_MS = int(SIG.replace(tzinfo=timezone.utc).timestamp() * 1000)
BAR = 900_000


def klines(spec, n=16, flat=(100.0, 100.5, 99.5, 100.0)):
    out = []
    for i in range(n):
        o, h, l, c = spec.get(i, flat)
        ot = SIG_MS + i * BAR
        out.append({"open_time": ot, "close_time": ot + BAR - 1, "open": o, "high": h, "low": l, "close": c})
    return out


def add_signal(db, status="executed", signal_ts=SIG, reject_reason=None, direction="long"):
    from shared.models import TradeSignal

    with db() as s:
        sig = TradeSignal(symbol="ETHUSDT", direction=direction, status=status, entry_price=100.0, stop_loss=98.0 if direction == "long" else 102.0,
                          take_profit=104.0 if direction == "long" else 96.0, signal_ts=signal_ts, indicators={"atr": 1.0},
                          reject_reason=reject_reason, leverage=1, outcome_recorded=False)
        s.add(sig)
        s.flush()
        return sig.id


def resolver(kl):
    from signal_tracker.resolver import SignalResolver

    ex = MagicMock()
    ex.get_klines.return_value = kl
    return SignalResolver(exchange=ex), ex


@pytest.mark.parametrize("status", ["pending", "expired", "rejected", "approved", "executed"])
def test_every_status_is_labelled_including_executed(db, status):
    sid = add_signal(db, status=status, reject_reason="paused" if status == "rejected" else None)
    r, _ = resolver(klines({2: (100.5, 104.2, 100.3, 104)}))
    done = r.resolve_all()
    assert [d.signal_id for d in done] == [sid]
    from shared.models import SignalOutcome
    with db() as s:
        o = s.query(SignalOutcome).one()
        assert (o.outcome, o.r_multiple, o.horizon_hours, o.ambiguous_bar) == ("tp_hit", pytest.approx(1.5), 4, False)
        assert o.mfe_r == pytest.approx(2.0) and o.fees_r > 0 and o.bars_to_outcome == 3
        assert o.reach_1r is True and o.taker_fills == 4 and o.maker_fills == 0 and o.taker_notional_r > 0


def test_not_labelled_before_horizon_or_without_signal_ts_or_twice(db):
    add_signal(db, signal_ts=datetime.utcnow() - timedelta(hours=1))   # horizon not over
    add_signal(db, signal_ts=None)                                      # pre-phase-2 row
    r, ex = resolver(klines({}))
    assert r.resolve_all() == [] and not ex.get_klines.called
    sid = add_signal(db)
    assert len(r.resolve_all()) == 1
    assert r.resolve_all() == []                                        # already has an outcome


def test_drift_without_touching_levels_is_neutral_not_tp_or_sl(db):
    add_signal(db)
    r, _ = resolver(klines({15: (100, 101.9, 99.5, 101.9)}))  # +0.95R drift, TP1 not reached, no stop
    (res,) = r.resolve_all()
    assert res.outcome == "neutral" and res.label.r_multiple == pytest.approx(0.95)


def test_incomplete_klines_are_retried_later(db):
    add_signal(db)
    r, _ = resolver(klines({}, n=9))
    assert r.resolve_all() == []
    from shared.models import SignalOutcome
    with db() as s:
        assert s.query(SignalOutcome).count() == 0


def test_quadrants_only_selector_rejections_are_decisions():
    q = determine_decision_quadrant
    assert q("executed", "tp_hit") == "true_positive" and q("approved", "sl_hit") == "false_positive"
    assert q("rejected", "tp_hit", reject_reason="selector: below threshold") == "missed_opportunity"
    assert q("rejected", "sl_hit", reject_reason="selector: below threshold") == "correct_rejection"
    for reason in ("paused", "news_block: p(adverse_event)=0.93", "Asset exposure for X too high", "execution_error: boom"):
        assert q("rejected", "tp_hit", reject_reason=reason) == "not_decided"
        assert q("rejected", "sl_hit", reject_reason=reason) == "not_decided"
    assert q("expired", "tp_hit") == "not_decided" and q("executed", "neutral") == "neutral"
    assert q("rejected", "tp_hit", has_rejection=True, reject_reason="manual") == "not_decided"  # human override is not a selector decision
