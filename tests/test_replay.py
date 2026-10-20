"""Replay engine: no look-ahead, dedupe, resume, determinism, and 'live card == replay card'."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pandas as pd
import pytest

from synthetic import M15, make_klines

AS_OF = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)  # 15:00 Almaty, inside the session
AS_OF_MS = int(AS_OF.timestamp() * 1000)
H1, H4 = 3_600_000, 14_400_000


def kl(n, end_open_ms, step, seed, drift):
    return make_klines(n, end_open_ms, seed=seed, drift=drift, step_ms=step)


def series(symbol, seed, drift, n_future=64):
    """History up to AS_OF plus n_future 15m candles after it (for labels and more steps)."""
    from signal_generator.replay.engine import SeriesData

    last15 = AS_OF_MS - M15 + n_future * M15
    k15 = kl(2900 + n_future, last15, M15, seed, drift)
    k1h = kl(120 + n_future // 4, (AS_OF_MS - H1) + (n_future // 4) * H1, H1, seed + 1, drift * 4)
    k4h = kl(60 + n_future // 16, (AS_OF_MS - H4) + (n_future // 16) * H4, H4, seed + 2, drift * 16)
    funding = pd.DataFrame({"calc_time": [AS_OF_MS - 8 * H1, AS_OF_MS - 1], "rate": [0.0002, 0.0001]})
    oi = pd.DataFrame({"ts": [AS_OF_MS - 4 * H1 - 60_000, AS_OF_MS - 60_000], "open_interest": [1000.0, 1100.0]})
    return SeriesData(symbol, pd.DataFrame(k15), pd.DataFrame(k1h), pd.DataFrame(k4h), funding, oi), (k15, k1h, k4h)


def relaxed(**kw):
    from signal_generator.replay.engine import ReplaySettings

    base = dict(horizon_hours=4, session_gate=False, min_confidence=0.0, min_confluence=0)
    base.update(kw)
    return ReplaySettings(**base)


def find_pair():
    """Seeds/drift for which both SOL and the BTC reference produce a candidate at AS_OF."""
    from signal_generator.replay.engine import replay_steps

    for seed in range(1, 50):
        for drift in (0.0006, -0.0006):
            sol, raw = series("SOLUSDT", seed, drift)
            btc, _ = series("BTCUSDT", seed + 100, drift)
            rows, _ = replay_steps(sol, btc, AS_OF, AS_OF, relaxed(), tick_size=0.01)
            if rows:
                return seed, drift, sol, btc, raw, rows[0]
    pytest.skip("no synthetic setup found")


def test_engine_never_passes_unclosed_or_future_candles(monkeypatch):
    """Spy on what the engine hands to analyze_frame: every frame must be fully closed at as_of."""
    import signal_generator.replay.engine as engine

    seen = []
    real = engine.analyze_frame

    def spy(df15, df1h, df4h, ctx, cfg=None):
        limit = int(ctx.as_of.timestamp() * 1000)
        for df, step in ((df15, M15), (df1h, H1), (df4h, H4), (ctx.df_btc_base, M15), (ctx.df_btc_htf, H1)):
            if df is not None and len(df):
                seen.append(int(df["open_time"].iloc[-1]) + step <= limit)
        return real(df15, df1h, df4h, ctx, cfg)

    monkeypatch.setattr(engine, "analyze_frame", spy)
    sol, _ = series("SOLUSDT", 3, 0.0006)
    btc, _ = series("BTCUSDT", 103, 0.0006)
    engine.replay_steps(sol, btc, AS_OF, AS_OF + timedelta(hours=3), relaxed(), tick_size=0.01)
    assert seen and all(seen), "a frame contained a candle with close_time > as_of"


def test_candidate_equals_analysis_of_data_cut_at_as_of():
    from signal_generator.analysis import AnalysisContext, analyze_frame

    seed, drift, sol, btc, (k15, k1h, k4h), row = find_pair()
    cut = AS_OF_MS

    def prefix(df, step, n=None):
        out = df[df["open_time"] + step <= cut]
        return out.tail(n) if n else out  # the same window lengths the live scanner fetches

    ctx = AnalysisContext(symbol="SOLUSDT", as_of=AS_OF, funding_rate=0.0001, open_interest=1100.0, open_interest_4h_ago=1000.0,
                          liquidations=None, df_btc_base=prefix(btc.k15, M15, 2880), df_btc_htf=prefix(btc.k1h, H1, 100), tick_size=0.01,
                          dry_run=True, min_confidence=0.0, min_confluence=0)
    direct = analyze_frame(prefix(sol.k15, M15, 2880), prefix(sol.k1h, H1, 60), prefix(sol.k4h, H4, 50), ctx)
    assert direct.card_inputs.to_dict() == row["card_inputs"] and direct.confidence == row["confidence"]


def test_live_card_equals_replay_card_byte_for_byte():
    from shared.cards.card_v1 import render_card
    from signal_generator.scanner import MarketScanner

    seed, drift, sol, btc, (k15, k1h, k4h), row = find_pair()
    live_k15 = k15[: 2900 + 1][-2881:]  # the last 2881 candles: 2880 closed + the forming one, as the live fetch returns them
    ex = MagicMock()
    ex.get_klines_paged = AsyncMock(return_value=live_k15)
    closed = lambda ks, step: [k for k in ks if k["open_time"] + step <= AS_OF_MS]
    ex.get_klines = AsyncMock(side_effect=lambda symbol, interval, limit=0, **kw: closed({"1h": k1h, "4h": k4h}[interval], {"1h": H1, "4h": H4}[interval])[-(limit - 1):])  # + the forming candle in reality
    ex.get_funding_rate = AsyncMock(return_value={"funding_rate": 0.0001})
    ex.get_open_interest = AsyncMock(return_value={"open_interest": 1100.0})
    ex.get_open_interest_hist = AsyncMock(return_value=[{"timestamp": AS_OF_MS - 4 * H1 - 60_000, "open_interest": 1000.0}])
    ex.get_exchange_info = AsyncMock(return_value={"symbols": [{"symbol": "SOLUSDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}]})
    scanner = MarketScanner(async_exchange=ex, exchange=MagicMock())
    scanner.service_config = scanner.service_config.model_copy(update={"min_confidence": 0.0, "min_confluence": 0})

    btc_closed15 = btc.k15[btc.k15["open_time"] + M15 <= AS_OF_MS]
    btc_closed1h = btc.k1h[btc.k1h["open_time"] + H1 <= AS_OF_MS]
    live = asyncio.run(scanner.analyze_symbol("SOLUSDT", as_of=AS_OF, df_btc_base=btc_closed15.tail(2880), df_btc_htf=btc_closed1h.tail(100)))

    assert live is not None
    assert render_card(live.card_inputs).encode() == row["card_text"].encode()  # no news on either side
    assert live.card_inputs.to_dict() == row["card_inputs"]


def test_dedupe_no_new_signal_while_previous_is_active():
    from signal_generator.replay.engine import replay_steps

    sol, _ = series("SOLUSDT", 3, 0.0006, n_future=200)
    btc, _ = series("BTCUSDT", 103, 0.0006, n_future=200)
    rows, _ = replay_steps(sol, btc, AS_OF, AS_OF + timedelta(hours=40), relaxed(), tick_size=0.01)
    assert len(rows) >= 2
    for prev, nxt in zip(rows, rows[1:]):
        bars = prev["label"]["bars_to_outcome"] if prev["label"] else 16
        gap = datetime.fromisoformat(nxt["signal_ts"].replace("Z", "+00:00")) - datetime.fromisoformat(prev["signal_ts"].replace("Z", "+00:00"))
        assert gap >= timedelta(minutes=15 * bars)


def test_session_gate_skips_quiet_hours_like_live():
    from signal_generator.replay.engine import replay_steps

    sol, _ = series("SOLUSDT", 3, 0.0006, n_future=200)
    btc, _ = series("BTCUSDT", 103, 0.0006, n_future=200)
    night = AS_OF.replace(hour=20)  # 01:00 Almaty
    gated, _ = replay_steps(sol, btc, night, night, relaxed(session_gate=True), tick_size=0.01)
    assert gated == []


def test_replay_is_deterministic():
    from signal_generator.replay.engine import replay_steps

    sol, _ = series("SOLUSDT", 3, 0.0006, n_future=120)
    btc, _ = series("BTCUSDT", 103, 0.0006, n_future=120)
    a, _ = replay_steps(sol, btc, AS_OF, AS_OF + timedelta(hours=20), relaxed(), tick_size=0.01)
    b, _ = replay_steps(sol, btc, AS_OF, AS_OF + timedelta(hours=20), relaxed(), tick_size=0.01)
    assert a and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert all("approved" not in r["card_text"].lower() for r in a)


def test_resume_gives_the_same_shards_as_an_uninterrupted_run(tmp_path, monkeypatch):
    import signal_generator.replay.runner as runner
    from signal_generator.replay.engine import ReplaySettings, replay_steps as real_steps

    sol, _ = series("SOLUSDT", 3, 0.0006, n_future=200)
    btc, _ = series("BTCUSDT", 103, 0.0006, n_future=200)

    class FakeBV:
        def __init__(self, *a, **k): pass
        def tick_sizes(self): return {"SOLUSDT": 0.01}
        def close(self): pass

    monkeypatch.setattr(runner, "BinanceVision", FakeBV)
    monkeypatch.setattr(runner, "load_series", lambda bv, symbol, first, last, intervals=None, lookback=None: sol if symbol == "SOLUSDT" else btc)

    # "months" are just chunk labels here: two chunks inside the synthetic history
    def task(run_dir):
        return {"symbol": "SOLUSDT", "months": ["2026-10", "2026-11"], "run_dir": str(run_dir), "data_dir": str(tmp_path),
                "settings": relaxed().to_dict(), "date_from": "2026-10-14", "date_to": "2026-10-16"}

    full_dir, resumed_dir = tmp_path / "full", tmp_path / "resumed"
    runner.process_symbol(task(full_dir))

    calls = {"n": 0}

    def crash_on_second_chunk(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt("killed")
        return real_steps(*a, **k)

    monkeypatch.setattr(runner, "replay_steps", crash_on_second_chunk)
    with pytest.raises(KeyboardInterrupt):
        runner.process_symbol(task(resumed_dir))
    assert (resumed_dir / "shards" / "SOLUSDT" / "2026-10.jsonl").exists()
    assert not (resumed_dir / "shards" / "SOLUSDT" / "2026-11.jsonl").exists()

    monkeypatch.setattr(runner, "replay_steps", real_steps)
    runner.process_symbol(task(resumed_dir))

    for name in ("2026-10.jsonl", "2026-11.jsonl", "2026-10.state.json", "2026-11.state.json"):
        assert (full_dir / "shards" / "SOLUSDT" / name).read_bytes() == (resumed_dir / "shards" / "SOLUSDT" / name).read_bytes()


def test_finalize_numbers_rows_by_time_and_symbol(db, tmp_path):
    from shared.models import ReplayCandidate, ReplayRun
    import signal_generator.replay.runner as runner

    with db() as s:
        s.add(ReplayRun(run_id="r1", status="running", date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 2)))
    base = {"direction": "long", "entry_price": 1.0, "stop_loss": 0.9, "take_profit": 1.2, "risk_reward_ratio": 2.0, "confidence": 80.0,
            "technical_score": 70.0, "card_schema_version": "card_v1", "card_inputs": {}, "card_text": "x",
            "label": {"outcome": "neutral", "r_multiple": 0.0, "mfe_r": 0.1, "mae_r": -0.1, "bars_to_outcome": 16, "horizon_hours": 4,
                      "ambiguous_bar": False, "fees_r": 0.1, "reach_1r": None, "taker_fills": 2, "maker_fills": 0,
                      "taker_notional_r": 40.0, "maker_notional_r": 0.0}}
    shard_dir = tmp_path / "shards"
    for sym, ts in (("ZZZUSDT", "2026-01-01T08:00:00Z"), ("AAAUSDT", "2026-01-01T09:00:00Z"), ("AAAUSDT", "2026-01-01T08:00:00Z")):
        d = shard_dir / sym
        d.mkdir(parents=True, exist_ok=True)
        with (d / f"2026-01-{ts[11:13]}.jsonl").open("a") as f:
            f.write(json.dumps({**base, "symbol": sym, "signal_ts": ts}) + "\n")
    assert runner.finalize("r1", tmp_path) == 3
    with db() as s:
        rows = s.query(ReplayCandidate).order_by(ReplayCandidate.n).all()
        assert [(r.n, r.symbol, r.signal_ts.hour) for r in rows] == [(1, "AAAUSDT", 8), (2, "ZZZUSDT", 8), (3, "AAAUSDT", 9)]
        assert rows[0].taker_fills == 2 and rows[0].taker_notional_r == 40.0
        assert s.get(ReplayRun, "r1").status == "done" and s.get(ReplayRun, "r1").candidates_count == 3
    assert runner.finalize("r1", tmp_path) == 3  # re-running replaces, no unique violation
