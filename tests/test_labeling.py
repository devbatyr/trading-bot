"""label_outcome on synthetic 15m bars: R accounting, conservative ties, no look-ahead, short mirrors."""

from datetime import datetime, timezone

import pandas as pd
import pytest

from shared.labeling import label_outcome

SIG = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
SIG_MS = int(SIG.timestamp() * 1000)
BAR = 900_000
ENTRY, SL, TP = 100.0, 98.0, 104.0  # R = 2, TP = 2R
ATR = 1.0
HORIZON = 4  # 16 bars


def bars(spec, n=16, start_ms=SIG_MS, flat=(100.0, 100.5, 99.5, 100.0)):
    """spec: {bar_index: (open, high, low, close)}; other bars are flat inside (99.5, 100.5)."""
    rows = []
    for i in range(n):
        o, h, l, c = spec.get(i, flat)
        rows.append({"open_time": start_ms + i * BAR, "open": o, "high": h, "low": l, "close": c})
    return pd.DataFrame(rows)


def label(spec, direction="long", entry=ENTRY, sl=SL, tp=TP, fees=0.0005, **kw):
    return label_outcome(direction, entry, sl, tp, ATR, kw.pop("df", None) if "df" in kw else bars(spec), HORIZON, fees, SIG)


def test_clean_tp_hit():
    # bar 2 reaches +2R (104): TP1 50%@1R, TP2 30%@2R, rest@TP(2R)  => R = 0.5*1 + 0.3*2 + 0.2*2 = 1.5
    r = label({2: (100.5, 104.2, 100.3, 104)})
    assert r.outcome == "tp_hit" and r.r_multiple == pytest.approx(1.5)
    assert r.bars_to_outcome == 3 and not r.ambiguous_bar
    assert r.mfe_r == pytest.approx(2.0)  # clipped at the TP level


def test_clean_sl_hit():
    r = label({3: (100, 100.4, 97.5, 98)})
    assert r.outcome == "sl_hit" and r.r_multiple == pytest.approx(-1.0)
    assert r.mae_r == pytest.approx(-1.0) and r.mfe_r == pytest.approx(0.25)  # flat bars reached +0.5 price = +0.25R
    assert r.bars_to_outcome == 4 and not r.ambiguous_bar


def test_tp1_then_breakeven_stop():
    # bar 1 touches +1R (102) only; bar 5 falls back to entry => 0.5R banked, rest stopped at 0
    after_tp1 = (101.0, 101.4, 100.6, 101.0)  # stays above entry
    spec = {i: after_tp1 for i in range(2, 16)}
    spec.update({1: (100, 102.1, 100.2, 101), 5: (101, 101, 99.9, 100)})
    r = label(None, df=bars(spec))
    assert r.outcome == "sl_hit" and r.r_multiple == pytest.approx(0.5)
    assert r.bars_to_outcome == 6 and r.mfe_r == pytest.approx(1.05) and not r.ambiguous_bar


def test_tp1_tp2_then_trailing_exit():
    # +1R, then +2R reached but TP is far (tp=110 => 5R): trailing stop (1 ATR behind the best) then fires
    spec = {1: (100, 102.1, 100.2, 102), 2: (102, 104.1, 102, 104), 3: (104, 106.0, 104, 105.5), 4: (105.5, 105.6, 104.8, 105.0)}
    r = label(spec, tp=110.0)
    # fills: 0.5@1R, 0.3@2R; trailing stop after bar 3 = 106 - 1 = 105 => runner exits at 105 = 2.5R
    assert r.outcome == "sl_hit"
    assert r.r_multiple == pytest.approx(0.5 * 1.0 + 0.3 * 2.0 + 0.2 * 2.5)
    assert r.bars_to_outcome == 5


def test_neutral_closes_remainder_at_last_close():
    r = label({}, df=bars({15: (100, 100.5, 99.5, 101.0)}))
    assert r.outcome == "neutral" and r.bars_to_outcome == 16
    assert r.r_multiple == pytest.approx(0.5)  # (101-100)/2R-risk


def test_ambiguous_bar_stop_wins_and_is_flagged():
    r = label({2: (100, 104.5, 97.5, 101)})  # both SL and TP inside one bar
    assert r.outcome == "sl_hit" and r.r_multiple == pytest.approx(-1.0) and r.ambiguous_bar is True


def test_tp1_bar_that_also_touches_entry_counts_breakeven():
    r = label({2: (100, 102.5, 99.9, 101)})  # +1R and back to entry in one bar (SL 98 untouched)
    assert r.outcome == "sl_hit" and r.r_multiple == pytest.approx(0.5) and r.ambiguous_bar is True


def test_short_is_the_mirror_image():
    mirror = bars({2: (99.6, 99.7, 95.8, 96)})  # short: price falls 4 = 2R
    r = label(None, direction="short", sl=102.0, tp=96.0, df=mirror)
    assert r.outcome == "tp_hit" and r.r_multiple == pytest.approx(1.5)
    sl = label(None, direction="short", sl=102.0, tp=96.0, df=bars({3: (100, 102.5, 100, 102)}))
    assert sl.outcome == "sl_hit" and sl.r_multiple == pytest.approx(-1.0)


def test_fees_are_separate_and_positive():
    clean = label({2: (100.5, 104.2, 100.3, 104)})
    # entry 100*0.0005 + exits (0.5*102 + 0.3*104 + 0.2*104)*0.0005 = 0.05 + 0.0515... over risk 2
    assert clean.fees_r == pytest.approx((0.0005 * 100 + 0.0005 * (0.5 * 102 + 0.3 * 104 + 0.2 * 104)) / 2.0)
    assert label({2: (100.5, 104.2, 100.3, 104)}, fees=0.0).fees_r == 0.0
    assert clean.r_multiple == pytest.approx(1.5)  # r_multiple does not include fees


def test_no_look_ahead_bar_opened_before_signal_ts_is_ignored():
    early = [{"open_time": SIG_MS - BAR, "open": 100, "high": 110, "low": 90, "close": 100}]  # would hit SL and TP
    df = pd.concat([pd.DataFrame(early), bars({})], ignore_index=True)
    r = label_outcome("long", ENTRY, SL, TP, ATR, df, HORIZON, 0.0, SIG)
    assert r.outcome == "neutral" and r.bars_to_outcome == 16 and not r.ambiguous_bar
    # and bars after the horizon are ignored too
    late = pd.DataFrame([{"open_time": SIG_MS + 16 * BAR, "open": 100, "high": 110, "low": 90, "close": 100}])
    assert label_outcome("long", ENTRY, SL, TP, ATR, pd.concat([bars({}), late], ignore_index=True), HORIZON, 0.0, SIG).outcome == "neutral"


def test_incomplete_window_is_not_labelled():
    assert label_outcome("long", ENTRY, SL, TP, ATR, bars({}, n=10), HORIZON, 0.0, SIG) is None
    shifted = bars({}, start_ms=SIG_MS + BAR)  # first bar is not the one right after the signal
    assert label_outcome("long", ENTRY, SL, TP, ATR, shifted, HORIZON, 0.0, SIG) is None


def test_horizon_is_configurable():
    r = label_outcome("long", ENTRY, SL, TP, ATR, bars({}, n=32), 8, 0.0, SIG)
    assert r.horizon_hours == 8 and r.bars_to_outcome == 32


def test_position_manager_uses_the_same_constants_with_unchanged_values():
    import inspect
    import order_executor.position_manager as pm
    from shared import labeling

    assert (labeling.TP1_R, labeling.TP1_FRACTION, labeling.TP2_R, labeling.TP2_FRACTION) == (1.0, 0.5, 2.0, 0.3)
    assert (labeling.TRAIL_ATR_MULT, labeling.TRAIL_ACTIVATION_R) == (1.0, 1.5)  # the values the manager used as literals
    src = inspect.getsource(pm)
    for name in ("TP1_R", "TP1_FRACTION", "TP2_R", "TP2_FRACTION", "TRAIL_ATR_MULT", "TRAIL_ACTIVATION_R"):
        assert name in src


def test_reach_1r_true_false_null_and_fill_accounting():
    # +1R then break-even stop: reached before the stop -> true even though the outcome is sl_hit
    after = {i: (101.0, 101.4, 100.6, 101.0) for i in range(2, 16)}
    after.update({1: (100, 102.1, 100.2, 101), 5: (101, 101, 99.9, 100)})
    r = label(None, df=bars(after))
    assert r.outcome == "sl_hit" and r.reach_1r is True
    # stopped without ever reaching +1R -> false
    assert label({3: (100, 100.4, 97.5, 98)}).reach_1r is False
    # stop and +1R inside one bar: the stop is taken first -> not reached
    amb = label({2: (100, 102.5, 97.5, 101)})
    assert amb.reach_1r is False and amb.ambiguous_bar is True
    # neither stop nor +1R within the horizon -> null; neutral that reached +1R -> true
    assert label({}).reach_1r is None
    assert label({}, df=bars({15: (100, 102.2, 100.1, 100.4)})).reach_1r is True
    # a full TP always reached +1R
    tp = label({2: (100.5, 104.2, 100.3, 104)})
    assert tp.reach_1r is True
    # taker fills: entry + 3 exits; fees_r == taker_fee * taker_notional_r and the notional lets slippage be added later
    assert (tp.taker_fills, tp.maker_fills, tp.maker_notional_r) == (4, 0, 0.0)
    assert tp.fees_r == pytest.approx(0.0005 * tp.taker_notional_r, abs=1e-5)
