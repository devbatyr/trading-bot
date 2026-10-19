"""Synthetic Binance-style klines for analysis/replay tests (deterministic)."""

import numpy as np

M15 = 900_000


def make_klines(n: int, end_open_ms: int, seed: int = 1, drift: float = 0.0004, vol: float = 0.003, start_price: float = 100.0, step_ms: int = M15):
    """n candles whose LAST open_time is end_open_ms; geometric random walk with drift."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    close = start_price * np.exp(np.cumsum(rets))
    open_ = np.concatenate([[start_price], close[:-1]])
    spread = np.abs(rng.normal(0, vol, n)) * close * 0.6
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.uniform(800, 1200, n) * (1 + 2 * (rng.random(n) > 0.9))
    out = []
    for i in range(n):
        ot = end_open_ms - (n - 1 - i) * step_ms
        out.append({
            "open_time": ot, "open": float(open_[i]), "high": float(high[i]), "low": float(low[i]), "close": float(close[i]),
            "volume": float(volume[i]), "close_time": ot + step_ms - 1, "quote_volume": float(volume[i] * close[i]),
            "trades": 100, "taker_buy_volume": float(volume[i] * 0.55), "taker_buy_quote_volume": float(volume[i] * close[i] * 0.55),
        })
    return out
