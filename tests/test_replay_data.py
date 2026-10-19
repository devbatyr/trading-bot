"""Replay data layer: archive fallbacks, caching, normalisation (no network)."""

from datetime import date

import pandas as pd

from signal_generator.replay.data import KLINE_COLUMNS, BinanceVision, _normalise_klines

CSV = pd.DataFrame({
    "open_time": [1767225600000, 1767226500000], "open": [1, 2], "high": [2, 3], "low": [0.5, 1], "close": [1.5, 2.5], "volume": [10, 11],
    "close_time": [1767226499999, 1767227399999], "quote_volume": [100, 110], "count": [5, 6], "taker_buy_volume": [4, 5],
    "taker_buy_quote_volume": [40, 50], "ignore": [0, 0],
})


class Stub(BinanceVision):
    def __init__(self, tmp, today):
        super().__init__(tmp, today=today)
        self.urls = []

    def _download_csv(self, url, **kw):
        self.urls.append(url)
        return CSV.copy() if "monthly" in url and "2026-01" in url else None


def test_old_finished_month_without_monthly_archive_does_not_probe_daily_files(tmp_path):
    bv = Stub(tmp_path, today=date(2026, 10, 19))
    df = bv.klines("NEWUSDT", "15m", date(2026, 3, 1), date(2026, 3, 31))  # monthly 404, month ended months ago
    assert df.empty and len(bv.urls) == 1 and "monthly" in bv.urls[0]


def test_recent_finished_month_falls_back_to_daily_archives(tmp_path):
    bv = Stub(tmp_path, today=date(2026, 10, 3))
    bv.klines("NEWUSDT", "15m", date(2026, 9, 1), date(2026, 9, 30))
    assert sum("daily" in u for u in bv.urls) == 30  # September's monthly file is not published yet


def test_monthly_archive_is_cached_and_normalised(tmp_path):
    bv = Stub(tmp_path, today=date(2026, 10, 19))
    a = bv.klines("BTCUSDT", "15m", date(2026, 1, 1), date(2026, 1, 31))
    n_requests = len(bv.urls)
    b = bv.klines("BTCUSDT", "15m", date(2026, 1, 1), date(2026, 1, 31))
    assert len(bv.urls) == n_requests and a.equals(b)  # second call served from parquet
    assert list(a.columns) == KLINE_COLUMNS and a["open_time"].dtype == "int64" and "trades" in a.columns


def test_normalise_handles_microsecond_timestamps_and_header_rows():
    micro = CSV.copy()
    micro["open_time"] *= 1000
    micro["close_time"] *= 1000
    assert _normalise_klines(micro)["open_time"].iloc[0] == 1767225600000
    assert _normalise_klines(pd.DataFrame(columns=CSV.columns)).empty
