"""Historical public market data from data.binance.vision (USD-M futures), cached on disk as parquet.

No API keys, read-only. Monthly archives are used for finished months, daily archives for the rest.
Layout under ``REPLAY_DATA_DIR``:
  klines/<interval>/<SYMBOL>/<YYYY-MM>.parquet     candles (complete months only)
  klines_daily/<interval>/<SYMBOL>/<YYYY-MM-DD>.parquet
  funding/<SYMBOL>/<YYYY-MM>.parquet               settled funding rates
  metrics/<SYMBOL>/<YYYY-MM-DD>.parquet             5-minute open interest
  exchange_info.json                                tick sizes (current exchange info)
"""

import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import pandas as pd

BASE = "https://data.binance.vision/data/futures/um"
LISTING = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
KLINE_COLUMNS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "trades",
                 "taker_buy_volume", "taker_buy_quote_volume"]
DAILY_FALLBACK_DAYS = 10  # monthly archives appear within days after a month ends; before that use daily ones
NEGATIVE_CACHE_AFTER_DAYS = 60  # a missing archive older than this will never appear


def month_start(d: date) -> date:
    return d.replace(day=1)


def next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def months_between(start: date, end: date):
    cur = month_start(start)
    while cur <= end:
        yield cur
        cur = next_month(cur)


def _ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def _normalise_klines(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns={"count": "trades"})
    if df.empty or str(df["open_time"].iloc[0]).lstrip("-").isalpha():
        return pd.DataFrame(columns=KLINE_COLUMNS)
    df = df[KLINE_COLUMNS].copy()
    for c in ("open_time", "close_time", "trades"):
        df[c] = pd.to_numeric(df[c]).astype("int64")
    if len(df) and df["open_time"].iloc[0] > 10**14:  # microseconds
        df["open_time"] //= 1000
        df["close_time"] //= 1000
    for c in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_volume", "taker_buy_quote_volume"):
        df[c] = pd.to_numeric(df[c]).astype("float64")
    return df.sort_values("open_time").drop_duplicates("open_time").reset_index(drop=True)


class BinanceVision:
    def __init__(self, root: str | Path, workers: int = 16, today: Optional[date] = None):
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self.workers = workers
        self.today = today or datetime.now(timezone.utc).date()
        self._http = httpx.Client(timeout=60.0, headers={"User-Agent": "trading-bot-replay/1.0"}, follow_redirects=True)

    def close(self) -> None:
        self._http.close()

    # ---- low level ---------------------------------------------------------------------------------------
    def _download_csv(self, url: str, **read_kwargs) -> Optional[pd.DataFrame]:
        """DataFrame of the single CSV in the zip, or None on 404."""
        last = None
        for attempt in range(4):
            try:
                r = self._http.get(url)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    return pd.read_csv(z.open(z.namelist()[0]), **read_kwargs)
            except (httpx.HTTPError, zipfile.BadZipFile) as e:
                last = e
        raise RuntimeError(f"download failed after retries: {url}: {last}")

    def _cached(self, path: Path, fetch, negative_ok: bool) -> pd.DataFrame:
        if path.exists():
            return pd.read_parquet(path)
        df = fetch()
        if df is None:
            if negative_ok:
                path.parent.mkdir(parents=True, exist_ok=True)
                pd.DataFrame().to_parquet(path)
            return pd.DataFrame()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        df.to_parquet(tmp)
        tmp.replace(path)
        return df

    def _old(self, d: date) -> bool:
        return (self.today - d).days > NEGATIVE_CACHE_AFTER_DAYS

    # ---- symbols -----------------------------------------------------------------------------------------
    def symbols(self) -> list[str]:
        """All USD-M perpetual symbols (USDT-quoted, no delivery contracts) that ever had monthly klines."""
        cache = self.root / "symbols.json"
        if cache.exists() and (datetime.now().timestamp() - cache.stat().st_mtime) < 86400:
            return json.loads(cache.read_text())
        symbols, marker = [], ""
        while True:
            r = self._http.get(LISTING, params={"delimiter": "/", "prefix": "data/futures/um/monthly/klines/", "marker": marker})
            r.raise_for_status()
            import re
            found = re.findall(r"<Prefix>data/futures/um/monthly/klines/([^/<]+)/</Prefix>", r.text)
            symbols += found
            if "<IsTruncated>true</IsTruncated>" not in r.text:
                break
            marker = re.findall(r"<NextMarker>([^<]+)</NextMarker>", r.text)[0]
        symbols = sorted({s for s in symbols if s.endswith("USDT") and "_" not in s})
        cache.write_text(json.dumps(symbols))
        return symbols

    # ---- klines ------------------------------------------------------------------------------------------
    def _daily_klines(self, symbol: str, interval: str, day: date) -> pd.DataFrame:
        path = self.root / "klines_daily" / interval / symbol / f"{day:%Y-%m-%d}.parquet"
        url = f"{BASE}/daily/klines/{symbol}/{interval}/{symbol}-{interval}-{day:%Y-%m-%d}.zip"
        return self._cached(path, lambda: self._download_csv(url), negative_ok=self._old(day))

    def _month_klines(self, symbol: str, interval: str, month: date) -> pd.DataFrame:
        path = self.root / "klines" / interval / symbol / f"{month:%Y-%m}.parquet"
        if path.exists():
            return pd.read_parquet(path)
        url = f"{BASE}/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{month:%Y-%m}.zip"
        raw = self._download_csv(url) if next_month(month) <= self.today else None
        if raw is not None:
            df = _normalise_klines(raw)
            complete = True
        elif next_month(month) <= self.today and (self.today - next_month(month)).days > DAILY_FALLBACK_DAYS:
            # A finished month whose monthly archive is missing has no data (symbol not listed yet / delisted):
            # do not probe 30 daily archives that cannot exist.
            df = pd.DataFrame(columns=KLINE_COLUMNS)
            complete = True
        else:
            days = [month + timedelta(days=i) for i in range((next_month(month) - month).days) if month + timedelta(days=i) < self.today]
            parts = [_normalise_klines(self._daily_klines(symbol, interval, d)) for d in days]
            parts = [p for p in parts if len(p)]
            df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=KLINE_COLUMNS)
            complete = next_month(month) <= self.today and len(days) == (next_month(month) - month).days
        if complete or (len(df) == 0 and self._old(next_month(month))):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            df.to_parquet(tmp)
            tmp.replace(path)
        return df

    def klines(self, symbol: str, interval: str, start: date, end: date) -> pd.DataFrame:
        """Candles with open_time in [start, end + 1 day), ascending. Empty frame when the symbol had no data."""
        months = list(months_between(start, end))
        with ThreadPoolExecutor(min(self.workers, max(len(months), 1))) as pool:
            parts = list(pool.map(lambda m: self._month_klines(symbol, interval, m), months))
        parts = [p for p in parts if len(p)]
        if not parts:
            return pd.DataFrame(columns=KLINE_COLUMNS)
        df = pd.concat(parts, ignore_index=True)
        return df[(df["open_time"] >= _ms(start)) & (df["open_time"] < _ms(end + timedelta(days=1)))].reset_index(drop=True)

    # ---- funding -----------------------------------------------------------------------------------------
    def funding(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        """Settled funding rates [calc_time (ms), rate]; months not yet archived come from the public REST endpoint."""
        parts = []
        for month in months_between(start, end):
            path = self.root / "funding" / symbol / f"{month:%Y-%m}.parquet"
            if path.exists():
                parts.append(pd.read_parquet(path))
                continue
            df = None
            if next_month(month) <= self.today:
                raw = self._download_csv(f"{BASE}/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month:%Y-%m}.zip")
                if raw is not None:
                    df = pd.DataFrame({"calc_time": raw["calc_time"].astype("int64"), "rate": raw["last_funding_rate"].astype(float)})
            if df is None:
                df = self._funding_rest(symbol, month)
            if next_month(month) <= self.today and (df is not None):
                path.parent.mkdir(parents=True, exist_ok=True)
                df.to_parquet(path)
            parts.append(df)
        parts = [p for p in parts if p is not None and len(p)]
        if not parts:
            return pd.DataFrame(columns=["calc_time", "rate"])
        return pd.concat(parts, ignore_index=True).sort_values("calc_time").drop_duplicates("calc_time").reset_index(drop=True)

    def _funding_rest(self, symbol: str, month: date) -> pd.DataFrame:
        end = min(next_month(month), self.today)
        try:
            r = self._http.get("https://fapi.binance.com/fapi/v1/fundingRate",
                               params={"symbol": symbol, "startTime": _ms(month), "endTime": _ms(end), "limit": 1000})
            r.raise_for_status()
            rows = r.json()
            return pd.DataFrame({"calc_time": [int(x["fundingTime"]) for x in rows], "rate": [float(x["fundingRate"]) for x in rows]})
        except httpx.HTTPError:
            return pd.DataFrame(columns=["calc_time", "rate"])

    # ---- open interest -----------------------------------------------------------------------------------
    def _daily_metrics(self, symbol: str, day: date) -> pd.DataFrame:
        path = self.root / "metrics" / symbol / f"{day:%Y-%m-%d}.parquet"

        def fetch():
            raw = self._download_csv(f"{BASE}/daily/metrics/{symbol}/{symbol}-metrics-{day:%Y-%m-%d}.zip")
            if raw is None:
                return None
            ts = pd.to_datetime(raw["create_time"], utc=True)
            return pd.DataFrame({"ts": ts.dt.as_unit("ms").astype("int64"),  # explicit unit: pandas infers us/s/ms
                                 "open_interest": pd.to_numeric(raw["sum_open_interest"])})

        return self._cached(path, fetch, negative_ok=self._old(day))

    def open_interest(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        """5-minute open interest [ts (ms), open_interest] for days start..end (days without an archive are absent)."""
        days = [start + timedelta(days=i) for i in range((min(end, self.today - timedelta(days=1)) - start).days + 1)]
        with ThreadPoolExecutor(self.workers) as pool:
            parts = list(pool.map(lambda d: self._daily_metrics(symbol, d), days))
        parts = [p for p in parts if len(p)]
        if not parts:
            return pd.DataFrame(columns=["ts", "open_interest"])
        return pd.concat(parts, ignore_index=True).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)

    # ---- exchange info -----------------------------------------------------------------------------------
    def tick_sizes(self) -> dict[str, float]:
        """Price tick sizes from the CURRENT exchange info (historic tick sizes are not archived)."""
        path = self.root / "exchange_info.json"
        if not path.exists():
            r = self._http.get("https://fapi.binance.com/fapi/v1/exchangeInfo")
            r.raise_for_status()
            ticks = {s["symbol"]: float(f["tickSize"]) for s in r.json().get("symbols", []) for f in s.get("filters", [])
                     if f.get("filterType") == "PRICE_FILTER"}
            path.write_text(json.dumps(ticks))
        return json.loads(path.read_text())
