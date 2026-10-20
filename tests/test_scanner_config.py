"""ScannerConfig: defaults == E00, 1h base, regime filters without look-ahead, live == replay."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from synthetic import M15, make_klines

H1, H4, D1 = 3_600_000, 14_400_000, 86_400_000
WED = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)  # Wednesday, inside the session
SAT = WED + timedelta(days=3)


def ms(dt):
    return int(dt.timestamp() * 1000)


def build(symbol, seed, drift, as_of, n_future=48):
    """Series with 15m/1h/4h/1d history up to ``as_of`` plus a future for labels (all frames end after as_of)."""
    from signal_generator.replay.engine import SeriesData
    import pandas as pd

    a = ms(as_of)

    def kl(n, step, n_fut, s, d):
        return pd.DataFrame(make_klines(n + n_fut, a - step + n_fut * step, seed=s, drift=d, step_ms=step))

    return SeriesData(
        symbol, kl(2900, M15, n_future * 4, seed, drift), kl(800, H1, n_future, seed + 1, drift * 4),
        kl(80, H4, max(n_future // 4, 2), seed + 2, drift * 16),
        pd.DataFrame({"calc_time": [a - 8 * H1, a - 1], "rate": [0.0002, 0.0001]}),
        pd.DataFrame({"ts": [a - 4 * H1 - 60_000, a - 60_000], "open_interest": [1000.0, 1100.0]}),
        kl(70, D1, 3, seed + 3, drift * 64),
    )


def settings(scanner=None, **kw):
    from signal_generator.replay.engine import ReplaySettings

    base = dict(horizon_hours=4, session_gate=False, min_confidence=0.0, min_confluence=0)
    base.update(kw)
    if scanner is not None:
        base["scanner"] = scanner
    return ReplaySettings(**base)


def find(as_of, scanner=None, hours=0):
    """A (sol, btc, rows) triple for which the replay produces at least one candidate at as_of."""
    from signal_generator.replay.engine import replay_steps

    for seed in range(1, 60):
        for drift in (0.0006, -0.0006):
            sol, btc = build("SOLUSDT", seed, drift, as_of), build("BTCUSDT", seed + 100, drift, as_of)
            rows, _ = replay_steps(sol, btc, as_of, as_of + timedelta(hours=hours), settings(scanner), tick_size=0.01)
            if rows:
                return sol, btc, rows
    pytest.skip("no synthetic setup found")


def dump(rows):
    return json.dumps(rows, sort_keys=True)


# ---- E00 equivalence -------------------------------------------------------------------------------------------

def test_default_config_equals_explicit_default_byte_for_byte():
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import replay_steps

    sol, btc, _ = find(WED)
    explicit = ScannerConfig.from_dict(json.loads(json.dumps(ScannerConfig().to_dict())))  # as read from a JSON file
    a, sa = replay_steps(sol, btc, WED, WED + timedelta(hours=12), settings(), tick_size=0.01)
    b, sb = replay_steps(sol, btc, WED, WED + timedelta(hours=12), settings(explicit), tick_size=0.01)
    assert a and dump(a) == dump(b) and sa == sb
    assert all(r["card_text"].startswith("SETUP") and "Timeframe: 15m" in r["card_text"] for r in a)


def test_config_file_rejects_unknown_fields_and_ignores_meta(tmp_path):
    from shared.scanner_config import ScannerConfig

    p = tmp_path / "x.json"
    p.write_text(json.dumps({"id": "E99", "description": "d", "hypothesis": "h", "min_atr_pct": 0.5}))
    cfg = ScannerConfig.from_file(p)
    assert cfg.experiment_id == "E99" and cfg.min_atr_pct == 0.5
    p.write_text(json.dumps({"slippage": 1}))
    with pytest.raises(ValueError):
        ScannerConfig.from_file(p)


# ---- 1h base: closed candles, parity with live ------------------------------------------------------------------

def one_hour():
    from shared.scanner_config import ScannerConfig

    return ScannerConfig(experiment_id="T1H", base_timeframe="1h")


def test_one_hour_base_steps_hourly_and_sees_only_closed_candles(monkeypatch):
    import signal_generator.replay.engine as engine

    seen = []
    real = engine.analyze_frame

    def spy(base, h1, h2, ctx, cfg=None):
        limit = ms(ctx.as_of)
        for df, step in ((base, H1), (h1, H4), (h2, D1), (ctx.df_btc_base, H1), (ctx.df_btc_htf, H4)):
            if df is not None and len(df):
                seen.append(int(df["open_time"].iloc[-1]) + step <= limit)  # 1h candle closed iff open + 1h <= as_of; 1d only closed
        assert int(base["open_time"].iloc[-1]) == limit - H1
        return real(base, h1, h2, ctx, cfg)

    monkeypatch.setattr(engine, "analyze_frame", spy)
    sol, btc = build("SOLUSDT", 3, 0.0006, WED), build("BTCUSDT", 103, 0.0006, WED)
    engine.replay_steps(sol, btc, WED, WED + timedelta(hours=5), settings(one_hour()), tick_size=0.01)
    assert len(seen) >= 10 and all(seen)


def test_one_hour_live_card_equals_replay_card_byte_for_byte():
    from shared.cards.card_v1 import render_card
    from signal_generator.scanner import MarketScanner

    cfg = one_hour()
    sol, btc, rows = find(WED, cfg)
    row = rows[0]
    forming = lambda df, step: df[df["open_time"] + step <= ms(WED) + step]  # closed candles + the forming one
    to_k = lambda df: df.to_dict("records")
    ex = MagicMock()
    ex.get_klines_paged = AsyncMock(return_value=to_k(forming(sol.k1h, H1))[-(cfg.base_window_bars + 1):])
    ex.get_klines = AsyncMock(side_effect=lambda symbol, interval, limit=0, **kw: to_k(
        forming(sol.k4h if interval == "4h" else sol.k1d, H4 if interval == "4h" else D1))[-limit:])
    ex.get_funding_rate = AsyncMock(return_value={"funding_rate": 0.0001})
    ex.get_open_interest = AsyncMock(return_value={"open_interest": 1100.0})
    ex.get_open_interest_hist = AsyncMock(return_value=[{"timestamp": ms(WED) - 4 * H1 - 60_000, "open_interest": 1000.0}])
    ex.get_exchange_info = AsyncMock(return_value={"symbols": [{"symbol": "SOLUSDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}]})
    scanner = MarketScanner(async_exchange=ex, exchange=MagicMock(), scanner_config=cfg)
    scanner.service_config = scanner.service_config.model_copy(update={"min_confidence": 0.0, "min_confluence": 0})

    closed = lambda df, step, n: df[df["open_time"] + step <= ms(WED)].tail(n)
    live = asyncio.run(scanner.analyze_symbol(
        "SOLUSDT", as_of=WED, df_btc_base=closed(btc.k1h, H1, cfg.base_window_bars), df_btc_htf=closed(btc.k4h, H4, cfg.btc_htf_window_bars)))
    assert live is not None
    assert render_card(live.card_inputs).encode() == row["card_text"].encode()
    assert live.card_inputs.to_dict() == row["card_inputs"]
    assert live.card_inputs.timeframe == "1h" and "Timeframe: 1h" in row["card_text"]


def test_one_hour_labels_use_hourly_bars_and_stop_first():
    cfg = one_hour()
    _, _, rows = find(WED, cfg)
    label = rows[0]["label"]
    assert label is not None and label["horizon_hours"] == 4 and label["bars_to_outcome"] <= 4


# ---- regime filters ---------------------------------------------------------------------------------------------

def test_skip_weekends_cuts_saturday_only():
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import replay_steps

    sol, btc, rows = find(SAT)
    assert rows
    cut, _ = replay_steps(sol, btc, SAT, SAT, settings(ScannerConfig(skip_weekends=True)), tick_size=0.01)
    assert cut == []
    # the same market on a Wednesday (3 days earlier, same hour) is not touched by the filter
    kept, _ = replay_steps(*_shift(sol, btc, -3), WED, WED, settings(ScannerConfig(skip_weekends=True)), tick_size=0.01)
    plain, _ = replay_steps(*_shift(sol, btc, -3), WED, WED, settings(), tick_size=0.01)
    assert kept and [r["entry_price"] for r in kept] == [r["entry_price"] for r in plain]


def _shift(sol, btc, days):
    from signal_generator.replay.engine import SeriesData

    def sh(s):
        d = days * D1
        frames = {}
        for name in ("k15", "k1h", "k4h", "k1d"):
            f = getattr(s, name).copy()
            f["open_time"] = f["open_time"] + d
            frames[name] = f
        fund, oi = s.funding.copy(), s.oi.copy()
        fund["calc_time"] += d
        oi["ts"] += d
        return SeriesData(s.symbol, frames["k15"], frames["k1h"], frames["k4h"], fund, oi, frames["k1d"])

    return sh(sol), sh(btc)


def test_min_atr_pct_cuts_low_volatility_using_only_as_of_information():
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import replay_steps

    sol, btc, rows = find(WED)
    atr_pct = rows[0]["card_inputs"]["atr_pct"]
    below, _ = replay_steps(sol, btc, WED, WED, settings(ScannerConfig(min_atr_pct=atr_pct * 0.9)), tick_size=0.01)
    above, _ = replay_steps(sol, btc, WED, WED, settings(ScannerConfig(min_atr_pct=atr_pct * 1.1)), tick_size=0.01)
    assert len(below) == 1 and above == []
    # no look-ahead: dropping every candle after as_of changes nothing
    from signal_generator.replay.engine import SeriesData

    def cut(s):
        return SeriesData(s.symbol, *(getattr(s, n)[getattr(s, n)["open_time"] + st <= ms(WED)] for n, st in (("k15", M15), ("k1h", H1), ("k4h", H4))),
                          s.funding, s.oi, s.k1d[s.k1d["open_time"] + D1 <= ms(WED)])

    truncated, _ = replay_steps(cut(sol), cut(btc), WED, WED, settings(ScannerConfig(min_atr_pct=atr_pct * 0.9)), tick_size=0.01)
    assert [r["card_text"] for r in truncated] == [r["card_text"] for r in below]


def test_one_signal_per_symbol_per_day_in_replay_and_live():
    from shared.scanner_config import ScannerConfig
    from signal_generator.analysis import blocked_by_daily_limit
    from signal_generator.replay.engine import replay_steps
    from signal_generator.scanner import MarketScanner

    cfg = ScannerConfig(one_signal_per_symbol_per_day=True)
    sol, btc, _ = find(WED)
    day_start = WED.replace(hour=0)
    plain, _ = replay_steps(sol, btc, day_start + timedelta(hours=9), day_start + timedelta(hours=23, minutes=45), settings(), tick_size=0.01)
    one, _ = replay_steps(sol, btc, day_start + timedelta(hours=9), day_start + timedelta(hours=23, minutes=45), settings(cfg), tick_size=0.01)
    days = [r["signal_ts"][:10] for r in one]
    assert one and len(days) == len(set(days))
    assert len(plain) >= len(one)

    # the shared rule: same UTC day blocks, the next day does not, a disabled rule never blocks
    assert blocked_by_daily_limit(cfg, WED.replace(hour=1), WED)
    assert not blocked_by_daily_limit(cfg, WED - timedelta(days=1), WED)
    assert not blocked_by_daily_limit(ScannerConfig(), WED.replace(hour=1), WED)

    # live scanner applies the same rule before doing any I/O
    scanner = MarketScanner(async_exchange=MagicMock(), exchange=MagicMock(), scanner_config=cfg)
    scanner._last_signal_ts = lambda symbol: WED.replace(hour=1)
    assert asyncio.run(scanner.analyze_symbol("SOLUSDT", as_of=WED)) is None
    assert not scanner.async_exchange.get_klines_paged.called


def test_sl_options_change_only_the_stop():
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import replay_steps

    sol, btc, rows = find(WED)
    base = rows[0]
    wide, _ = replay_steps(sol, btc, WED, WED, settings(ScannerConfig(sl_atr_mult=3.0, use_order_block_sl=False)), tick_size=0.01)
    assert wide
    d = lambda r: abs(r["entry_price"] - r["stop_loss"])
    assert d(wide[0]) > d(base) * 0.999 and wide[0]["direction"] == base["direction"]


def test_run_id_carries_the_experiment_id_and_settings_round_trip():
    from datetime import date

    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import ReplaySettings
    from signal_generator.replay.runner import default_run_id

    assert default_run_id(date(2026, 1, 1), date(2026, 8, 31), "abcdef123") == "replay-2026-01-01-2026-08-31-abcdef1"  # E00 id unchanged
    assert default_run_id(date(2026, 1, 1), date(2026, 8, 31), "abcdef123", "E01") == "E01-replay-2026-01-01-2026-08-31-abcdef1"
    s = settings(ScannerConfig(experiment_id="E01", min_atr_pct=0.4, base_timeframe="1h"))
    again = ReplaySettings.from_dict(json.loads(json.dumps(s.to_dict())))
    assert again == s and again.to_dict()["scanner"]["min_atr_pct"] == 0.4


def test_intervals_needed_and_cli_flags(monkeypatch):
    from shared.scanner_config import ScannerConfig
    from signal_generator.replay import __main__ as cli

    assert ScannerConfig().intervals_needed() == ["15m", "1h", "4h"]
    assert one_hour().intervals_needed() == ["1h", "4h", "1d"]  # no 15m download when labels are on the base timeframe
    assert ScannerConfig(base_timeframe="1h", label_timeframe="15m").intervals_needed() == ["15m", "1h", "4h", "1d"]

    captured = {}
    monkeypatch.setattr(cli, "run_replay", lambda *a, **k: captured.update(k) or "rid")
    import tempfile, os
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "E77.json")
        open(path, "w").write(json.dumps({"id": "E77", "base_timeframe": "1h"}))
        assert cli.main(["run", "--from", "2026-01-01", "--to", "2026-01-02", "--config", path]) == 0
    assert captured["workers"] == 2 and captured["config"].experiment_id == "E77" and captured["config"].base_timeframe == "1h"


def test_e00_file_is_the_default_config_and_replays_identically():
    from pathlib import Path

    from shared.scanner_config import ScannerConfig
    from signal_generator.replay.engine import replay_steps

    cfg = ScannerConfig.from_file(Path(__file__).resolve().parents[1] / "experiments" / "E00.json")
    assert cfg == ScannerConfig() and cfg.experiment_id == "E00"
    sol, btc, _ = find(WED)
    a, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=8), settings(), tick_size=0.01)
    b, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=8), settings(cfg), tick_size=0.01)
    assert a and dump(a) == dump(b)


def test_lookback_covers_the_slowest_window_and_short_higher_frames_do_not_crash():
    import pandas as pd
    from shared.scanner_config import ScannerConfig
    from signal_generator.analysis import determine_higher_tf_trend

    assert ScannerConfig().lookback_days() == 32  # E00 loads exactly what it did before
    assert one_hour().lookback_days() >= 52  # 50 daily candles for the second higher frame
    short = pd.DataFrame({"close": [float(i) for i in range(1, 36)]})  # 20 <= len < 50: no EMA50
    long = pd.DataFrame({"close": [float(i) for i in range(1, 80)]})
    assert determine_higher_tf_trend(long, short) == "bullish"
    assert determine_higher_tf_trend(short, short) is None


# ---- E05 control: random direction -------------------------------------------------------------------------------

def control(seed=5):
    from shared.scanner_config import ScannerConfig

    return ScannerConfig(experiment_id="CTL", direction_override="random", direction_seed=seed)


def test_random_direction_is_deterministic_balanced_and_independent_of_order():
    from signal_generator.replay.engine import random_direction

    keys = [(s, WED + timedelta(hours=h)) for s in ("AUSDT", "BUSDT", "CUSDT") for h in range(200)]
    first = [random_direction(5, s, t) for s, t in keys]
    again = [random_direction(5, s, t) for s, t in reversed(keys)][::-1]
    assert first == again
    assert 0.4 < first.count("long") / len(first) < 0.6
    assert first != [random_direction(6, s, t) for s, t in keys]  # the seed matters


def test_override_mirrors_the_levels_and_keeps_everything_else():
    from signal_generator.replay.engine import replay_steps

    sol, btc, base_rows = find(WED, None, hours=30)
    flipped = None
    for seed in range(1, 40):  # find a seed that flips the first candidate
        rows, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=30), settings(control(seed)), tick_size=0.01)
        if rows and rows[0]["direction"] != base_rows[0]["direction"]:
            flipped = rows
            break
    assert flipped, "no seed flipped the first candidate"
    a, b = base_rows[0], flipped[0]
    assert a["signal_ts"] == b["signal_ts"] and a["entry_price"] == b["entry_price"]
    assert abs(a["entry_price"] - a["stop_loss"]) == pytest.approx(abs(b["entry_price"] - b["stop_loss"]), abs=1e-5)
    assert abs(a["take_profit"] - a["entry_price"]) == pytest.approx(abs(b["take_profit"] - b["entry_price"]), abs=1e-5)
    assert a["risk_reward_ratio"] == b["risk_reward_ratio"]
    assert (b["stop_loss"] < b["entry_price"]) == (b["direction"] == "long")
    assert b["card_inputs"]["direction"] == b["direction"] and b["card_inputs"]["stop_loss"] == b["stop_loss"]
    # the same config twice gives identical rows
    again, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=30), settings(control(seed)), tick_size=0.01)
    assert dump(again) == dump(flipped)


def test_default_config_has_no_override_and_live_services_refuse_it(tmp_path, monkeypatch):
    from shared.scanner_config import ScannerConfig, load_scanner_config
    from signal_generator.scanner import MarketScanner

    assert ScannerConfig().direction_override is None and ScannerConfig().direction_seed == 0
    p = tmp_path / "ctl.json"
    p.write_text(json.dumps({"id": "CTL", "direction_override": "random", "direction_seed": 5}))
    monkeypatch.setenv("SCANNER_CONFIG_PATH", str(p))
    with pytest.raises(ValueError):
        load_scanner_config()
    with pytest.raises(ValueError):
        MarketScanner(async_exchange=MagicMock(), exchange=MagicMock(), scanner_config=control())
    with pytest.raises(ValueError):
        ScannerConfig(direction_override="inverse")


# ---- trend filter and direction_override = trend ----------------------------------------------------------------------

def trend_cfg(**kw):
    from shared.scanner_config import ScannerConfig

    return ScannerConfig(experiment_id="T", base_timeframe="1h", trend_filter_days=20, **kw)


def test_trend_return_ignores_the_forming_daily_candle_and_needs_enough_history():
    import pandas as pd
    from signal_generator.analysis import trend_direction, trend_return

    as_of = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
    last_closed_open = ms(as_of.replace(hour=0)) - D1
    opens = [last_closed_open - (24 - i) * D1 for i in range(25)] + [ms(as_of.replace(hour=0))]  # the last one is forming at 10:00
    closes = [100.0 + i for i in range(25)] + [1.0]  # a crash in the forming candle must not count
    df = pd.DataFrame({"open_time": opens, "close": closes})
    assert trend_return(df, 20, as_of) == pytest.approx(124.0 / 104.0 - 1)
    assert trend_direction(trend_return(df, 20, as_of)) == "long"
    assert trend_return(df, 30, as_of) is None  # not enough closed candles
    flat = pd.DataFrame({"open_time": opens[:-1], "close": [100.0] * 25})
    assert trend_direction(trend_return(flat, 20, as_of)) is None  # exactly 0 -> dropped
    # at 00:00 sharp the candle that just closed is included
    midnight = as_of.replace(hour=0)
    assert trend_return(df, 20, midnight) == pytest.approx(124.0 / 104.0 - 1)


def test_trend_filter_keeps_only_signals_that_agree_with_the_20_day_return():
    from signal_generator.analysis import trend_direction, trend_return
    from signal_generator.replay.engine import replay_steps

    sol, btc, rows = find(WED, one_hour(), hours=40)
    plain = settings(one_hour())
    kept, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), settings(trend_cfg()), tick_size=0.01)
    ret = trend_return(sol.k1d, 20, WED)
    want = trend_direction(ret)
    assert all(r["direction"] == want for r in kept)
    base, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), plain, tick_size=0.01)
    assert len(kept) <= len(base) and base
    if want:
        assert any(r["direction"] != want for r in base) or len(kept) == len(base)  # the filter removes the disagreeing ones only


def test_direction_override_trend_sets_the_direction_to_the_sign_and_mirrors_levels():
    from signal_generator.analysis import trend_direction, trend_return
    from signal_generator.replay.engine import replay_steps

    sol, btc, _ = find(WED, one_hour(), hours=40)
    cfg = trend_cfg(direction_override="trend")
    rows, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), settings(cfg), tick_size=0.01)
    want = trend_direction(trend_return(sol.k1d, 20, WED))
    assert rows and all(r["direction"] == want for r in rows)
    assert all((r["stop_loss"] < r["entry_price"]) == (want == "long") for r in rows)
    # no scanner trend filter in this control: every scanner point of the unfiltered run is a point here (before dedupe shifts)
    base, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), settings(one_hour()), tick_size=0.01)
    assert rows[0]["signal_ts"] == base[0]["signal_ts"]


def test_control_applies_the_trend_filter_first_then_the_coin():
    from signal_generator.analysis import trend_direction, trend_return
    from signal_generator.replay.engine import random_direction, replay_steps

    sol, btc, _ = find(WED, one_hour(), hours=40)
    filtered, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), settings(trend_cfg()), tick_size=0.01)
    ctl, _ = replay_steps(sol, btc, WED, WED + timedelta(hours=40), settings(trend_cfg(direction_override="random", direction_seed=5)), tick_size=0.01)
    # same points as the filtered experiment until a flipped trade closes at another time than the original (dedupe then shifts
    # later points: the runs are paired by construction, not point for point)
    assert ctl and [r["signal_ts"] for r in ctl][:3] == [r["signal_ts"] for r in filtered][:3]
    for r in ctl:
        assert r["direction"] == random_direction(5, "SOLUSDT", datetime.strptime(r["signal_ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))


def test_trend_config_validation_and_live_refusal(tmp_path, monkeypatch):
    from shared.scanner_config import ScannerConfig, load_scanner_config

    with pytest.raises(ValueError):
        ScannerConfig(trend_filter_days=20)  # 15m base has no 1d frame
    with pytest.raises(ValueError):
        ScannerConfig(base_timeframe="1h", direction_override="trend")  # needs trend_filter_days
    assert ScannerConfig(base_timeframe="1h", trend_filter_days=20).lookback_days() >= 52
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"base_timeframe": "1h", "trend_filter_days": 20, "direction_override": "trend"}))
    monkeypatch.setenv("SCANNER_CONFIG_PATH", str(p))
    with pytest.raises(ValueError):
        load_scanner_config()
    p.write_text(json.dumps({"base_timeframe": "1h", "trend_filter_days": 20}))
    assert load_scanner_config().trend_filter_days == 20  # the filter itself is allowed live
