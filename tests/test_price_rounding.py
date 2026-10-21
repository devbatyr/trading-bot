"""Price levels sit on the exchange tick grid (never a fixed number of decimals): cheap coins keep their geometry."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest

from synthetic import M15, make_klines

from shared.price import snap_levels, snap_price

H1, H4, D1 = 3_600_000, 14_400_000, 86_400_000
WED = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
CHEAP, TICK = 4.5e-5, 1e-8  # DOGSUSDT-like


def on_grid(value, tick=TICK):
    return Decimal(str(value)) % Decimal(str(tick)) == 0


# ---- the function -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("direction,entry,sl,tp", [
    ("long", 0.00004468, 0.00004431, 0.00004543),      # ids 21563...: round(x, 6) turned entry and TP into one number
    ("short", 0.00004325, 0.00004361, 0.00004253),
])
def test_cheap_coin_levels_stay_distinct_and_on_the_grid(direction, entry, sl, tp):
    e, s, t = snap_levels(direction, entry, sl, tp, TICK)
    assert all(on_grid(v) for v in (e, s, t)) and len({e, s, t}) == 3
    assert abs(t - e) / abs(e - s) <= abs(tp - entry) / abs(entry - sl) + 1e-12   # R:R never better than the original


def test_old_fixed_decimals_really_collapsed_these_levels():
    assert round(0.00004468, 6) == round(0.00004543, 6) == 4.5e-05


def test_rounding_directions_are_conservative():
    assert snap_levels("long", 100.004, 99.0049, 101.0051, 0.01) == (100.0, 99.0, 101.0)   # stop down, target toward the entry
    assert snap_levels("short", 100.004, 101.0051, 99.0049, 0.01) == (100.0, 101.01, 99.01)


def test_unknown_tick_is_not_rounded():
    entry, sl, tp = 0.000044681234, 0.000044311234, 0.000045431234
    assert snap_levels("long", entry, sl, tp, None) == (entry, sl, tp)
    assert snap_price(entry, None, "down") == entry and snap_price(entry, 0, "up") == entry


def test_guard_degenerate_levels():
    assert snap_levels("long", 100.0, 99.999, 100.5, 0.01) is None            # stop == entry after rounding
    assert snap_levels("long", 100.0, 99.0, 100.001, 0.01) is None            # target == entry
    assert snap_levels("long", 100.0, 99.99, 101.0, 0.01) is None             # stop closer than 2 ticks
    assert snap_levels("long", 100.0, 99.98, 101.0, 0.01) is not None         # exactly 2 ticks is fine
    assert snap_levels("short", 100.0, 99.0, 98.0, 0.01) is None              # wrong side


# ---- analysis / replay on a synthetic cheap coin ---------------------------------------------------------------

def build(symbol, seed, drift, as_of, price, n_future=48):
    from signal_generator.replay.engine import SeriesData

    a = int(as_of.timestamp() * 1000)

    def kl(n, step, n_fut, s, d):
        return pd.DataFrame(make_klines(n + n_fut, a - step + n_fut * step, seed=s, drift=d, step_ms=step, start_price=price))

    return SeriesData(
        symbol, kl(2900, M15, n_future * 4, seed, drift), kl(800, H1, n_future, seed + 1, drift * 4), kl(80, H4, max(n_future // 4, 2), seed + 2, drift * 16),
        pd.DataFrame({"calc_time": [a - 8 * H1, a - 1], "rate": [0.0002, 0.0001]}),
        pd.DataFrame({"ts": [a - 4 * H1 - 60_000, a - 60_000], "open_interest": [1000.0, 1100.0]}),
        kl(70, D1, 3, seed + 3, drift * 64),
    )


def settings(**scanner_kw):
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import ReplaySettings

    return ReplaySettings(horizon_hours=4, session_gate=False, min_confidence=0.0, min_confluence=0, scanner=ScannerConfig(**scanner_kw))


def cheap_rows(tick, hours=6, **scanner_kw):
    from signal_generator.replay.engine import replay_steps

    for seed in range(1, 60):
        for drift in (0.0006, -0.0006):
            sol, btc = build("DOGSUSDT", seed, drift, WED, CHEAP), build("BTCUSDT", seed + 100, drift, WED, 100.0)
            rows, state = replay_steps(sol, btc, WED, WED + timedelta(hours=hours), settings(**scanner_kw), tick_size=tick)
            if rows:
                return rows, state, (sol, btc)
    pytest.skip("no synthetic setup found")


def test_cheap_coin_candidates_are_on_the_grid_and_labels_are_consistent():
    rows, _, _ = cheap_rows(TICK)
    for r in rows:
        e, s, t = r["entry_price"], r["stop_loss"], r["take_profit"]
        assert all(on_grid(v) for v in (e, s, t)) and s != e and t != e and abs(e - s) >= 2 * TICK
        lab = r["label"]
        if lab:
            assert not (lab["outcome"] == "tp_hit" and lab["mfe_r"] == 0)


def test_unknown_tick_leaves_the_levels_unrounded():
    rows, _, _ = cheap_rows(None)
    assert any(not on_grid(r["entry_price"]) or round(r["entry_price"], 6) != r["entry_price"] for r in rows)


def test_guard_counts_signals_dropped_for_degenerate_levels():
    from signal_generator.replay.engine import replay_steps

    rows, _, (sol, btc) = cheap_rows(TICK)
    dropped, state = replay_steps(sol, btc, WED, WED + timedelta(hours=6), settings(), tick_size=1e-4)   # tick ~ the whole stop
    assert dropped == [] and state.rejects.get("price_guard", 0) > 0
    assert state.to_dict()["rejects"] == state.rejects and type(state).from_dict(state.to_dict()).rejects == state.rejects


def test_random_control_mirrors_cheap_coin_levels_on_the_grid():
    plain, _, (sol, btc) = cheap_rows(TICK)
    from signal_generator.replay.engine import replay_steps

    ctl, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=6), settings(direction_override="random", direction_seed=5), tick_size=TICK)
    assert ctl
    for r in ctl:
        e, s, t = r["entry_price"], r["stop_loss"], r["take_profit"]
        assert all(on_grid(v) for v in (e, s, t)) and s != e and t != e
        assert (s < e < t) == (r["direction"] == "long")
        assert not (r["label"] and r["label"]["outcome"] == "tp_hit" and r["label"]["mfe_r"] == 0)


# ---- the live position manager -----------------------------------------------------------------------------------

def test_trailing_stop_of_a_cheap_coin_is_on_the_grid_and_moves(db):
    from order_executor.position_manager import SmartPositionManager
    from shared.models import ExecutedTrade, TradeStatus

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with db() as s:
        t = ExecutedTrade(symbol="DOGSUSDT", direction="long", status=TradeStatus.OPEN.value, entry_price=4.5e-5, entry_quantity=1000.0,
                          stop_loss_price=4.4e-5, take_profit_price=4.9e-5, leverage=1, opened_at=now - timedelta(minutes=5),
                          entry_filled_at=now - timedelta(minutes=5), remaining_quantity=1000.0)
        s.add(t)
        s.flush()
        tid = t.id
    ex = MagicMock()
    ex.get_ticker_price.return_value = 4.8e-5
    ex.get_klines.return_value = [{"high": 4.53e-5, "low": 4.5e-5, "close": 4.5e-5} for _ in range(30)]   # ATR 3e-7
    ex.get_exchange_info.return_value = {"symbols": [{"symbol": "DOGSUSDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.00000001"}]}]}
    SmartPositionManager(exchange=ex).manage_positions()
    with db() as s:
        t = s.get(ExecutedTrade, tid)
        assert t.trailing_stop_active and t.stop_loss_price > 4.5e-5 and on_grid(t.stop_loss_price) and on_grid(t.trailing_stop_price)
        assert t.stop_loss_price <= 4.8e-5 - 3e-7 + 1e-12     # rounded away from the price, never toward it


def test_trailing_stop_without_a_tick_size_is_not_rounded(db):
    from order_executor.position_manager import SmartPositionManager

    ex = MagicMock()
    ex.get_exchange_info.side_effect = RuntimeError("down")
    assert SmartPositionManager(exchange=ex).tick_size("DOGSUSDT") is None
