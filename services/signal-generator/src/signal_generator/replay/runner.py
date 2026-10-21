"""Replay orchestration: universe, per-symbol workers (processes), resumable shards, DB finalisation.

Work is split per symbol; a worker processes the symbol's months in order and writes one shard per
(symbol, month) atomically, together with the dedupe state at the end of that month. A rerun with the same run id
skips finished shards, so an interrupted run resumes where it stopped and gives identical results. When all symbols
are done the shards are merged into ``replay_candidates``, ordered by (signal_ts, symbol), numbered 1..N.
"""

import json
import multiprocessing
import subprocess
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from shared.cards.card_v1 import SCHEMA_VERSION
from shared.database import get_db
from shared.logger import get_logger
from shared.models import ReplayCandidate, ReplayProgress, ReplayRun

from signal_generator.config import service_config
from signal_generator.replay.data import BinanceVision, month_start, months_between, next_month
from shared.scanner_config import ScannerConfig
from signal_generator.replay.engine import ReplaySettings, ReplayState, SeriesData, replay_steps
from signal_generator.replay.universe import monthly_universe

logger = get_logger(__name__)

BTC = "BTCUSDT"
SERIES_FIELD = {"15m": "k15", "1h": "k1h", "4h": "k4h", "1d": "k1d"}
LOOKBACK_DAYS = 32  # > 30 days of 15m history needed by the percentile / correlation windows


def code_version() -> str:
    try:
        root = Path(__file__).resolve().parents[5]
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def _utc(d: date, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=timezone.utc)


def load_series(bv: BinanceVision, symbol: str, first: date, last: date, intervals: Optional[list[str]] = None,
                lookback_days: int = LOOKBACK_DAYS) -> SeriesData:
    """Candles of the needed intervals (default: 15m/1h/4h as before); the rest stay empty and are never read."""
    start = first - timedelta(days=lookback_days)
    end = last + timedelta(days=1)  # candles after the last step are needed to label the final signals
    wanted = intervals or ["15m", "1h", "4h"]
    frames = {SERIES_FIELD[tf]: bv.klines(symbol, tf, start, end) for tf in wanted}
    return SeriesData(symbol=symbol, funding=bv.funding(symbol, start, end), oi=bv.open_interest(symbol, start, end), **frames)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def process_symbol(task: dict) -> dict:
    """Worker: replay one symbol over its universe months; resumable by shard."""
    symbol = task["symbol"]
    run_dir = Path(task["run_dir"])
    settings = ReplaySettings.from_dict(task["settings"])
    months = [date.fromisoformat(m + "-01") for m in task["months"]]
    date_from, date_to = date.fromisoformat(task["date_from"]), date.fromisoformat(task["date_to"])

    pending = [m for m in months if not (run_dir / "shards" / symbol / f"{m:%Y-%m}.jsonl").exists()]
    series = btc = None
    if pending:
        bv = BinanceVision(task["data_dir"], workers=task.get("io_workers", 16))
        try:
            first, last = max(date_from, min(pending)), min(date_to, next_month(max(pending)) - timedelta(days=1))
            needed = settings.scanner.intervals_needed()
            lookback = settings.scanner.lookback_days()
            series = load_series(bv, symbol, first, last, needed, lookback)
            btc = series if symbol == BTC else load_series(bv, BTC, first, last, needed, lookback)
            tick = bv.tick_sizes().get(symbol)
        finally:
            bv.close()
    else:
        tick = None

    carry = ReplayState()
    total = 0
    for month in months:
        shard = run_dir / "shards" / symbol / f"{month:%Y-%m}.jsonl"
        state = run_dir / "shards" / symbol / f"{month:%Y-%m}.state.json"
        if shard.exists():
            carry = ReplayState.from_dict(json.loads(state.read_text()))
            total += sum(1 for _ in shard.open())
            continue
        start = _utc(max(date_from, month))
        end = min(_utc(date_to, 23, 45), _utc(next_month(month)) - timedelta(minutes=15))
        rows, carry = replay_steps(series, btc, start, end, settings, tick_size=tick, state=carry)
        _write_atomic(state, json.dumps(carry.to_dict()))
        _write_atomic(shard, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        total += len(rows)
    return {"symbol": symbol, "candidates": total, "rejects": dict(carry.rejects or {})}


def default_run_id(date_from: date, date_to: date, version: str, experiment_id: str = "E00") -> str:
    prefix = "replay" if experiment_id == "E00" else f"{experiment_id}-replay"
    return f"{prefix}-{date_from}-{date_to}-{version[:7]}"


def run_replay(
    date_from: date,
    date_to: date,
    run_id: Optional[str] = None,
    symbols: Optional[list[str]] = None,
    workers: int = 4,
    data_dir: Optional[str] = None,
    top_n: int = 50,
    settings: Optional[ReplaySettings] = None,
    session_gate: bool = True,
    config: Optional[ScannerConfig] = None,
) -> str:
    data_dir = data_dir or service_config.replay_data_dir
    version = code_version()
    settings = settings or ReplaySettings(
        horizon_hours=service_config.signal_tracking_window_hours,
        session_gate=session_gate,
        min_confidence=service_config.min_confidence,
        min_confluence=service_config.min_confluence,
        scanner=config or ScannerConfig(),
    )
    run_id = run_id or default_run_id(date_from, date_to, version, settings.scanner.experiment_id)
    run_dir = Path(data_dir).expanduser() / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if not (run_dir / "meta.json").exists():  # what readiness.py / the experiments journal need without a database
        _write_atomic(run_dir / "meta.json", json.dumps({
            "run_id": run_id, "code_version": version, "date_from": str(date_from), "date_to": str(date_to),
            "settings": settings.to_dict(),
        }, indent=1, sort_keys=True))

    bv = BinanceVision(data_dir)
    try:
        universe_path = run_dir / "universe.json"
        if universe_path.exists():
            universe = json.loads(universe_path.read_text())
        else:
            if symbols:  # explicit symbols for every month (no volume ranking)
                universe = {f"{m:%Y-%m}": list(symbols) for m in months_between(date_from, date_to)}
            else:
                logger.info("Selecting monthly universe (top by 30d volume before each month)", top_n=top_n)
                universe = monthly_universe(bv, date_from, date_to, top_n=top_n)
            _write_atomic(universe_path, json.dumps(universe, indent=1))
    finally:
        bv.close()

    per_symbol: dict[str, list[str]] = {}
    for month, syms in universe.items():
        for s in syms:
            per_symbol.setdefault(s, []).append(month)

    with get_db() as db:
        run = db.get(ReplayRun, run_id)
        if run is None:
            db.add(ReplayRun(
                run_id=run_id, status="running", date_from=_utc(date_from).replace(tzinfo=None), date_to=_utc(date_to).replace(tzinfo=None),
                params={"top_n": top_n, "workers": workers, **settings.to_dict(), "symbols": symbols,
                        "control_run": settings.scanner.direction_override is not None},  # control runs are never exported
                universe=universe, code_version=version, card_schema_version=SCHEMA_VERSION,
                symbols_total=len(per_symbol), started_at=datetime.utcnow(),
            ))
        else:
            run.status = "running"
            run.error = None

    tasks = [
        {"symbol": s, "months": sorted(ms), "run_dir": str(run_dir), "data_dir": str(data_dir), "settings": settings.to_dict(),
         "date_from": str(date_from), "date_to": str(date_to)}
        for s, ms in sorted(per_symbol.items())
    ]
    done = 0
    rejects: dict[str, int] = {}
    try:
        ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
            futures = {pool.submit(process_symbol, t): t["symbol"] for t in tasks}
            for fut in as_completed(futures):
                res = fut.result()
                done += 1
                for k, v in res["rejects"].items():
                    rejects[k] = rejects.get(k, 0) + v
                logger.info("Symbol replayed", symbol=res["symbol"], candidates=res["candidates"], done=done, total=len(tasks))
                with get_db() as db:
                    db.merge(ReplayProgress(run_id=run_id, symbol=res["symbol"], last_as_of=_utc(date_to, 23, 45).replace(tzinfo=None),
                                            done=True, candidates=res["candidates"]))
                    db.query(ReplayRun).filter(ReplayRun.run_id == run_id).update({"symbols_done": done})
        count = finalize(run_id, run_dir)
        _write_stats(run_dir, data_dir, per_symbol, rejects, count)
    except Exception as e:
        with get_db() as db:
            db.query(ReplayRun).filter(ReplayRun.run_id == run_id).update({"status": "failed", "error": str(e)[:1000]})
        raise
    logger.info("Replay finished", run_id=run_id, candidates=count)
    return run_id


def _write_stats(run_dir: Path, data_dir: str, per_symbol: dict, rejects: dict, candidates: int) -> None:
    """stats.json: guard counts and symbols without a tick size (their levels are not rounded at all)."""
    bv = BinanceVision(data_dir)
    try:
        ticks = bv.tick_sizes()
    finally:
        bv.close()
    unknown = sorted(s for s in per_symbol if s not in ticks)
    _write_atomic(run_dir / "stats.json", json.dumps({
        "candidates": candidates, "rejects": rejects, "symbols_without_tick_size": unknown,
    }, indent=1, sort_keys=True))
    logger.info("Replay guards", rejects=rejects, symbols_without_tick_size=len(unknown))


def finalize(run_id: str, run_dir: Path, batch: int = 1000) -> int:
    """Merge shards into replay_candidates ordered by (signal_ts, symbol); numbering is deterministic."""
    rows = []
    for shard in sorted((run_dir / "shards").glob("*/*.jsonl")):
        rows += [json.loads(line) for line in shard.open()]
    rows.sort(key=lambda r: (r["signal_ts"], r["symbol"]))

    with get_db() as db:
        db.query(ReplayCandidate).filter(ReplayCandidate.run_id == run_id).delete()
        for start in range(0, len(rows), batch):
            mappings = []
            for n, r in enumerate(rows[start:start + batch], start=start + 1):
                label = r["label"] or {}
                mappings.append({
                    "run_id": run_id, "n": n, "symbol": r["symbol"], "direction": r["direction"],
                    "signal_ts": datetime.strptime(r["signal_ts"], "%Y-%m-%dT%H:%M:%SZ"),
                    "entry_price": r["entry_price"], "stop_loss": r["stop_loss"], "take_profit": r["take_profit"],
                    "risk_reward_ratio": r["risk_reward_ratio"], "confidence": r["confidence"], "technical_score": r["technical_score"],
                    "card_schema_version": r["card_schema_version"], "card_inputs": r["card_inputs"], "card_text": r["card_text"],
                    "outcome": label.get("outcome"), "r_multiple": label.get("r_multiple"), "mfe_r": label.get("mfe_r"),
                    "mae_r": label.get("mae_r"), "bars_to_outcome": label.get("bars_to_outcome"),
                    "horizon_hours": label.get("horizon_hours"), "ambiguous_bar": label.get("ambiguous_bar"),
                    "fees_r": label.get("fees_r"), "reach_1r": label.get("reach_1r"), "taker_fills": label.get("taker_fills"),
                    "maker_fills": label.get("maker_fills"), "taker_notional_r": label.get("taker_notional_r"),
                    "maker_notional_r": label.get("maker_notional_r"), "created_at": datetime.utcnow(),
                })
            db.bulk_insert_mappings(ReplayCandidate, mappings)
        db.query(ReplayRun).filter(ReplayRun.run_id == run_id).update(
            {"status": "done", "candidates_count": len(rows), "finished_at": datetime.utcnow()}
        )
    return len(rows)
