"""analyze_frame is pure and shared by the live scanner and replay; no look-ahead."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from synthetic import M15, make_klines

AS_OF = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)  # 15:00 Almaty, inside the trading session
AS_OF_MS = int(AS_OF.timestamp() * 1000)
LAST_CLOSED_OPEN = AS_OF_MS - M15


def frames(extra_future=0, seed=3, drift=0.0006):
    """Closed history up to AS_OF plus optional forming/future candles after it."""
    k15 = make_klines(2900 + extra_future, LAST_CLOSED_OPEN + extra_future * M15, seed=seed, drift=drift)
    k1h = make_klines(100 + extra_future // 4, (AS_OF_MS - 3_600_000) + (extra_future // 4) * 3_600_000, seed=seed + 1, drift=drift * 4, step_ms=3_600_000)
    k4h = make_klines(60 + extra_future // 16, (AS_OF_MS - 14_400_000) + (extra_future // 16) * 14_400_000, seed=seed + 2, drift=drift * 16, step_ms=14_400_000)
    btc = make_klines(2900 + extra_future, LAST_CLOSED_OPEN + extra_future * M15, seed=seed + 5, drift=drift)
    btc1h = make_klines(100 + extra_future // 4, (AS_OF_MS - 3_600_000) + (extra_future // 4) * 3_600_000, seed=seed + 6, drift=drift * 4, step_ms=3_600_000)
    return k15, k1h, k4h, btc, btc1h


def ctx_for(btc, btc1h, **kw):
    from signal_generator.analysis import AnalysisContext

    base = dict(symbol="SOLUSDT", as_of=AS_OF, funding_rate=0.0001, open_interest=1100.0, open_interest_4h_ago=1000.0,
                liquidations=None, df_btc_base=pd.DataFrame(btc), df_btc_htf=pd.DataFrame(btc1h), tick_size=0.01,
                dry_run=True, min_confidence=0.0, min_confluence=0)
    base.update(kw)
    return AnalysisContext(**base)


def find_setup():
    """First seed that yields a signal with the relaxed thresholds (data is synthetic)."""
    from signal_generator.analysis import analyze_frame

    for seed in range(1, 40):
        for drift in (0.0006, -0.0006):
            k15, k1h, k4h, btc, btc1h = frames(seed=seed, drift=drift)
            res = analyze_frame(pd.DataFrame(k15), pd.DataFrame(k1h), pd.DataFrame(k4h), ctx_for(btc, btc1h))
            if res is not None:
                return seed, drift, res
    pytest.skip("no synthetic setup found")


def test_closed_only_drops_forming_and_future_candles():
    from signal_generator.analysis import closed_only

    df = pd.DataFrame(make_klines(10, LAST_CLOSED_OPEN + 3 * M15))  # 3 candles after the last closed one
    kept = closed_only(df, "15m", AS_OF)
    assert kept["open_time"].iloc[-1] == LAST_CLOSED_OPEN and len(kept) == 7
    assert (kept["open_time"] + M15 <= AS_OF_MS).all()
    # the candle that is open exactly at as_of is not closed
    assert closed_only(df, "15m", datetime.fromtimestamp((LAST_CLOSED_OPEN + 1) / 1000, tz=timezone.utc))["open_time"].iloc[-1] == LAST_CLOSED_OPEN - M15


def test_future_candles_do_not_change_the_result():
    """One long series; the 'past' view is its prefix, the 'polluted' view keeps wild candles after as_of."""
    from signal_generator.analysis import analyze_frame

    for seed in range(1, 60):
        for drift in (0.0006, -0.0006):
            k15, k1h, k4h, btc, btc1h = frames(extra_future=8, seed=seed, drift=drift)
            n15, n1h = len(k15) - 8, len(k1h) - 2
            past = analyze_frame(pd.DataFrame(k15[:n15]), pd.DataFrame(k1h[:n1h]), pd.DataFrame(k4h), ctx_for(btc[:n15], btc1h[:n1h]))
            if past is None:
                continue
            for k in k15[-8:] + btc[-8:] + k1h[-2:] + btc1h[-2:]:  # a look-ahead would change the answer
                k["close"] *= 3.0
                k["high"] *= 3.0
            polluted = analyze_frame(pd.DataFrame(k15), pd.DataFrame(k1h), pd.DataFrame(k4h), ctx_for(btc, btc1h))
            assert polluted == past
            return
    pytest.skip("no synthetic setup found")


def test_analyze_frame_is_deterministic_and_has_card_inputs():
    from signal_generator.analysis import analyze_frame

    seed, drift, first = find_setup()
    k15, k1h, k4h, btc, btc1h = frames(seed=seed, drift=drift)
    second = analyze_frame(pd.DataFrame(k15), pd.DataFrame(k1h), pd.DataFrame(k4h), ctx_for(btc, btc1h))
    assert first == second
    c = first.card_inputs
    assert first.signal_ts == AS_OF and c.signal_ts == "2026-10-14T10:00:00Z"
    assert c.session_mode == "ACTIVE" and c.timezone == "Asia/Almaty" and c.tick_size == 0.01
    assert c.atr_percentile is not None and c.atr_percentile_days == 30
    assert c.btc_corr is not None and -1 <= c.btc_corr <= 1 and c.btc_alignment in ("aligned", "opposed", "neutral")
    assert c.oi_change_4h_pct == pytest.approx(10.0) and c.liq_total_usd is None
    assert c.quote_volume_24h > 0 and c.confluence_total == 7 and len(c.confluences) == len(first.confluences)
    assert c.to_dict()["symbol"] == "SOLUSDT"


def test_live_path_equals_analyze_frame():
    """analyze_symbol (mocked exchange, forming candle present) == analyze_frame on the closed candles."""
    from signal_generator.analysis import analyze_frame
    from signal_generator.scanner import MarketScanner

    seed, drift, _ = find_setup()
    k15, k1h, k4h, btc, btc1h = frames(extra_future=1, seed=seed, drift=drift)  # +1 forming 15m candle
    ex = MagicMock()
    ex.get_klines_paged = AsyncMock(return_value=k15)
    ex.get_klines = AsyncMock(side_effect=lambda symbol, interval, limit=0, **kw: {"1h": k1h, "4h": k4h}[interval])
    ex.get_funding_rate = AsyncMock(return_value={"funding_rate": 0.0001})
    ex.get_open_interest = AsyncMock(return_value={"open_interest": 1100.0})
    oi_hist = [{"timestamp": AS_OF_MS - 4 * 3600 * 1000 - 60_000, "open_interest": 1000.0}, {"timestamp": AS_OF_MS, "open_interest": 1100.0}]
    ex.get_open_interest_hist = AsyncMock(return_value=oi_hist)
    ex.get_exchange_info = AsyncMock(return_value={"symbols": [{"symbol": "SOLUSDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}]})

    scanner = MarketScanner(async_exchange=ex, exchange=MagicMock())
    scanner.service_config = scanner.service_config.model_copy(update={"min_confidence": 0.0, "min_confluence": 0})
    live = asyncio.run(scanner.analyze_symbol("SOLUSDT", as_of=AS_OF, df_btc_base=pd.DataFrame(btc), df_btc_htf=pd.DataFrame(btc1h)))

    direct = analyze_frame(pd.DataFrame(k15), pd.DataFrame(k1h), pd.DataFrame(k4h), ctx_for(btc, btc1h))
    assert live is not None and live == direct
    from shared.cards.card_v1 import render_card

    assert render_card(live.card_inputs).encode() == render_card(direct.card_inputs).encode()


def test_save_signal_stores_signal_ts_and_card_inputs(db):
    from shared.models import TradeSignal
    from signal_generator.scanner import MarketScanner

    _, _, res = find_setup()
    scanner = MarketScanner(async_exchange=MagicMock(), exchange=MagicMock())
    sid = scanner._save_signal(res)
    with db() as s:
        row = s.get(TradeSignal, sid)
        assert row.signal_ts == AS_OF.replace(tzinfo=None) and row.card_inputs == res.card_inputs.to_dict()
