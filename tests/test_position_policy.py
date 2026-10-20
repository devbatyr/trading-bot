"""PositionPolicy: one object for labels and the live manager; variants change fills, costs and exits as specified."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest

from shared.labeling import label_outcome
from shared.position_policy import PositionPolicy

SIG = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
SIG_MS = int(SIG.timestamp() * 1000)
M15, H1 = 900_000, 3_600_000
ENTRY, SL, TP = 100.0, 98.0, 104.0  # risk 2, TP at 2R
FLAT = (100.6, 101.0, 100.3, 100.6)  # quiet bar above the entry


def bars(spec, n=16, step=M15, flat=FLAT):
    return pd.DataFrame([{"open_time": SIG_MS + i * step, **dict(zip(("open", "high", "low", "close"), spec.get(i, flat)))} for i in range(n)])


def label(spec=None, policy=None, direction="long", sl=SL, tp=TP, atr=1.0, n=16, step=M15, horizon=4, df=None):
    return label_outcome(direction, ENTRY, sl, tp, atr, df if df is not None else bars(spec or {}, n=n, step=step), horizon, 0.0005, SIG,
                         policy=policy, bar_ms=step)


# ---- the policy object -----------------------------------------------------------------------------------

def test_defaults_are_experiment_e00():
    p = PositionPolicy()
    assert p.partials == [(1.0, 0.5), (2.0, 0.3)] and p.breakeven_after_first_partial
    assert (p.trail_atr_mult, p.trail_activation_r, p.trail_after_last_partial) == (1.0, 1.5, True)
    assert (p.entry_mode, p.taker_fee, p.maker_fee, p.slippage, p.tp_fill_type) == ("market", 0.0005, 0.0002, 0.0, "taker")
    assert p.stagnation_exit_hours is None and p.trailing_enabled


def test_json_roundtrip_and_validation(tmp_path):
    p = PositionPolicy(partials=[(1.5, 1.0)], entry_mode="limit", maker_fee=0.0001, tp_fill_type="maker", trail_atr_mult=None)
    assert PositionPolicy.from_dict(p.to_dict()) == p and not p.trailing_enabled
    f = tmp_path / "p.json"
    f.write_text(__import__("json").dumps(p.to_dict()))
    assert PositionPolicy.from_file(f) == p
    for bad in ({"partials": [(1.0, 0.8), (2.0, 0.5)]}, {"entry_mode": "stop"}, {"tp_fill_type": "x"}, {"slippage": -1}):
        with pytest.raises(ValueError):
            PositionPolicy(**bad)
    with pytest.raises(ValueError, match="unknown"):
        PositionPolicy.from_dict({"parttials": []})


# ---- labelling with other policies -----------------------------------------------------------------------

def test_no_partials_whole_position_runs_to_tp_or_stop():
    p = PositionPolicy(partials=[], trail_atr_mult=None)
    tp = label({2: (100.5, 104.2, 100.3, 104)}, p)
    assert tp.outcome == "tp_hit" and tp.r_multiple == pytest.approx(2.0) and tp.taker_fills == 2  # entry + TP only
    sl = label({3: (100, 100.4, 97.5, 98)}, p)
    assert sl.outcome == "sl_hit" and sl.r_multiple == pytest.approx(-1.0) and sl.reach_1r is False
    # +1R reached and fallen back: with no partials and no break-even the stop is still the original one
    back = label({1: (100, 102.1, 100.3, 101), 4: (101, 101, 97.8, 98)}, p)
    assert back.outcome == "sl_hit" and back.r_multiple == pytest.approx(-1.0) and back.reach_1r is True


def test_trailing_off_vs_on():
    spec = {1: (100, 102.1, 100.2, 102), 2: (102, 104.1, 102, 104), 3: (104, 106.0, 104, 105.5), 4: (105.5, 105.6, 104.8, 105.0)}
    on = label(spec, tp=110.0)
    off = label(spec, PositionPolicy(trail_atr_mult=None, trail_activation_r=None), tp=110.0)
    assert on.outcome == "sl_hit" and on.bars_to_outcome == 5                      # trailing stop took the runner out
    assert off.outcome == "neutral" and off.bars_to_outcome == 16                  # nothing stops it: closes at the last close
    assert off.r_multiple == pytest.approx(0.5 * 1.0 + 0.3 * 2.0 + 0.2 * ((100.6 - 100.0) / 2.0))


def test_breakeven_can_be_switched_off():
    spec = {1: (100, 102.1, 100.3, 101), 3: (101, 101, 99.5, 99.6)}                # +1R, then back below entry, above SL
    be = label(spec, PositionPolicy(trail_atr_mult=None, trail_activation_r=None))
    no_be = label(spec, PositionPolicy(trail_atr_mult=None, trail_activation_r=None, breakeven_after_first_partial=False))
    assert be.outcome == "sl_hit" and be.r_multiple == pytest.approx(0.5)
    assert no_be.outcome == "neutral"                                              # stop stayed at 98, price never reached it


def test_limit_entry_filled_and_not_filled():
    limit = PositionPolicy(entry_mode="limit", limit_fill_bars=2, maker_fee=0.0002)
    # price drops to the entry level in bar 1 (within 2 bars), then rallies to TP
    filled = label({1: (100.5, 100.9, 99.9, 100.4), 3: (100.4, 104.3, 100.3, 104)}, limit)
    assert filled.outcome == "tp_hit" and filled.maker_fills == 1 and filled.taker_fills == 3 and filled.bars_to_outcome == 4
    # never comes back to the entry level in the first 2 bars -> no trade
    unfilled = label({}, limit)
    assert unfilled.outcome == "unfilled" and unfilled.r_multiple == 0 and unfilled.fees_r == 0
    # touches only in bar 3: too late
    late = label({3: (100.5, 100.9, 99.9, 100.4)}, limit)
    assert late.outcome == "unfilled"
    # short mirror: sell limit fills when the price rises to the entry level
    short = label({0: (99.5, 100.2, 99.4, 99.8), 2: (99.8, 99.9, 95.8, 96)}, limit, direction="short", sl=102.0, tp=96.0)
    assert short.outcome == "tp_hit" and short.maker_fills == 1


def test_limit_entry_stopped_inside_the_fill_bar_is_a_loss_and_flagged():
    limit = PositionPolicy(entry_mode="limit", limit_fill_bars=2)
    r = label({0: (100.4, 100.5, 97.5, 98)}, limit)  # fills at 100 and falls through the stop in the same bar
    assert r.outcome == "sl_hit" and r.r_multiple == pytest.approx(-1.0) and r.ambiguous_bar is True and r.bars_to_outcome == 1


def test_costs_by_fill_type_and_slippage_recompute_without_replay():
    spec = {2: (100.5, 104.2, 100.3, 104)}
    taker = label(spec, PositionPolicy())
    maker_tp = label(spec, PositionPolicy(tp_fill_type="maker"))
    assert taker.maker_fills == 0 and maker_tp.maker_fills == 3 and maker_tp.taker_fills == 1                  # entry stays taker
    assert maker_tp.fees_r < taker.fees_r
    assert maker_tp.fees_r == pytest.approx(0.0005 * maker_tp.taker_notional_r + 0.0002 * maker_tp.maker_notional_r, abs=1e-5)
    # slippage is charged on taker notional only and can be added afterwards from the stored notionals
    with_slip = label(spec, PositionPolicy(slippage=0.0003))
    assert with_slip.fees_r == pytest.approx(taker.fees_r + 0.0003 * taker.taker_notional_r, abs=1e-5)
    assert with_slip.r_multiple == taker.r_multiple


def test_stagnation_exit_is_modelled_only_when_enabled():
    spec = {i: (100.05, 100.2, 99.9, 100.1) for i in range(16)}                      # sits within 0.3 % of the entry
    off = label(spec)
    on = label(spec, PositionPolicy(stagnation_exit_hours=2.0, stagnation_min_move_pct=0.3))
    assert off.bars_to_outcome == 16 and on.bars_to_outcome == 8 and on.outcome == "neutral"   # 8 bars of 15m = 2 h


def test_one_hour_bars_and_horizon():
    spec = {3: (100.5, 104.3, 100.3, 104)}
    r = label(spec, n=12, step=H1, horizon=12)
    assert r.outcome == "tp_hit" and r.bars_to_outcome == 4 and r.horizon_hours == 12
    assert label(spec, n=11, step=H1, horizon=12) is None                              # window not complete yet
    assert label(spec, n=12, step=M15, horizon=12) is None                             # bar length must match the data


# ---- the live manager reads the same policy ----------------------------------------------------------------

def _open_trade(db, entry=100.0, sl=98.0, qty=10.0, hours_ago=0):
    from datetime import timedelta
    from shared.models import ExecutedTrade, TradeStatus

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with db() as s:
        t = ExecutedTrade(symbol="ETHUSDT", direction="long", status=TradeStatus.OPEN.value, entry_price=entry, entry_quantity=qty,
                          stop_loss_price=sl, take_profit_price=106.0, leverage=1, opened_at=now - timedelta(hours=hours_ago),
                          entry_filled_at=now - timedelta(hours=hours_ago), remaining_quantity=qty)
        s.add(t)
        s.flush()
        return t.id


def _manager(price, policy=None, atr=1.0):
    from order_executor.position_manager import SmartPositionManager

    ex = MagicMock()
    ex.get_ticker_price.return_value = price
    # 30 candles with a true range of `atr` -> ATR(14) == atr
    ex.get_klines.return_value = [{"high": 100 + atr, "low": 100.0, "close": 100.0} for _ in range(30)]
    return SmartPositionManager(exchange=ex, policy=policy) if policy is not None else SmartPositionManager(exchange=ex)


def _trade(db, tid):
    from shared.models import ExecutedTrade

    with db() as s:
        return s.get(ExecutedTrade, tid)


def test_manager_default_policy_takes_tp1_then_tp2_with_breakeven_and_trailing(db):
    tid = _open_trade(db)
    _manager(102.1).manage_positions()
    t = _trade(db, tid)
    assert t.tp1_hit and t.is_breakeven and t.stop_loss_price == 100.0
    assert t.remaining_quantity == pytest.approx(5.0) and t.partial_pnl == pytest.approx(5.0 * 2.1)
    _manager(104.2).manage_positions()
    t = _trade(db, tid)
    assert t.tp2_hit and t.trailing_stop_active and t.remaining_quantity == pytest.approx(2.0)


def test_manager_without_partials_or_trailing_does_nothing_until_the_stop(db):
    tid = _open_trade(db)
    policy = PositionPolicy(partials=[], trail_atr_mult=None, trail_activation_r=None)
    _manager(104.2, policy).manage_positions()
    t = _trade(db, tid)
    assert not t.tp1_hit and not t.tp2_hit and not t.trailing_stop_active and t.stop_loss_price == 98.0 and t.remaining_quantity == 10.0
    _manager(97.9, policy).manage_positions()
    assert _trade(db, tid).status == "closed"


def test_manager_single_partial_without_breakeven(db):
    tid = _open_trade(db)
    policy = PositionPolicy(partials=[(1.0, 0.4)], breakeven_after_first_partial=False, trail_atr_mult=None, trail_activation_r=None)
    _manager(102.3, policy).manage_positions()
    t = _trade(db, tid)
    assert t.tp1_hit and not t.is_breakeven and t.stop_loss_price == 98.0 and t.remaining_quantity == pytest.approx(6.0)


def test_manager_stagnation_exit_follows_the_policy(db):
    tid = _open_trade(db, hours_ago=3)
    _manager(100.1, PositionPolicy()).manage_positions()                       # label-default policy: stagnation off
    assert _trade(db, tid).status == "open"
    _manager(100.1).manage_positions()                                         # live default: on (2 h, 0.3 %)
    t = _trade(db, tid)
    assert t.status == "closed" and t.close_reason == "time_based_stagnant"


def test_manager_rejects_policies_it_cannot_run():
    from order_executor.position_manager import SmartPositionManager

    with pytest.raises(ValueError):
        SmartPositionManager(exchange=MagicMock(), policy=PositionPolicy(partials=[(1, .2), (2, .2), (3, .2)]))
    with pytest.raises(NotImplementedError):
        SmartPositionManager(exchange=MagicMock(), policy=PositionPolicy(entry_mode="limit"))
