"""Symbol universe per calendar month, chosen WITHOUT look-ahead.

For each month the universe is the top-N USDT perpetuals by quote volume over the 30 days BEFORE the month starts
(today's top-50 would be survivorship-biased). Symbols are taken from the archive listing, which includes
contracts that were later delisted. A symbol needs at least MIN_DAYS of daily candles in the window.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

from signal_generator.replay.data import BinanceVision, _ms, month_start, months_between

MIN_DAYS = 10
WINDOW_DAYS = 30


def volume_before(bv: BinanceVision, symbol: str, month: date) -> tuple[float, int]:
    """(30-day quote volume, number of daily candles) in [month - 30d, month)."""
    start = month - timedelta(days=WINDOW_DAYS)
    df = bv.klines(symbol, "1d", start, month - timedelta(days=1))
    if df.empty:
        return 0.0, 0
    window = df[(df["open_time"] >= _ms(start)) & (df["open_time"] < _ms(month))]
    return float(window["quote_volume"].sum()), len(window)


def monthly_universe(bv: BinanceVision, start: date, end: date, top_n: int = 50, candidates: list[str] | None = None) -> dict[str, list[str]]:
    symbols = candidates or bv.symbols()
    out: dict[str, list[str]] = {}
    for month in months_between(start, end):
        with ThreadPoolExecutor(bv.workers) as pool:
            rows = list(pool.map(lambda s: (s, *volume_before(bv, s, month)), symbols))
        ranked = sorted((r for r in rows if r[2] >= MIN_DAYS and r[1] > 0), key=lambda r: (-r[1], r[0]))
        out[f"{month:%Y-%m}"] = [s for s, _, _ in ranked[:top_n]]
    return out
