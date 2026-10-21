"""JSONL dataset export (docs/training/dataset-contract.md, section 1) shared by the HTTP endpoint and the CLI.

One serialisation function (:func:`build_row`) for both sources. Only rows that carry a label are exported, ordered by
``signal_ts`` (no shuffling, no split: the training side splits strictly by time).

  python -m api_gateway.dataset_export --out dataset.jsonl --from 2026-01-01 --to 2026-10-18 --source all
"""

import argparse
import hashlib
import heapq
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from datetime import date, datetime, timedelta
from typing import Iterator, Optional

from shared.cards.card_v1 import SCHEMA_VERSION, news_for_card
from shared.database import get_db
from shared.price import LEVEL_EQUALS_ENTRY, sanity_flags
from shared.models import ReplayCandidate, ReplayRun, SignalOutcome, TradeSignal

REACH_1R_INSTRUCTIONS = "Дойдёт ли цена до +1R (один размер стопа в сторону прибыли) раньше, чем до stop-loss, в течение горизонта сигнала?"
# docs/training/dataset-contract.md section 1: contract 1.2 = reach_1r question, fees_r / net_r / reach_1r labels, group_id
DATASET_CONTRACT = "1.2"
QUESTIONS = {"reach_1r": {"type": "noul", "instructions": REACH_1R_INSTRUCTIONS}}


def _iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _tp_hit(outcome: str) -> Optional[bool]:
    return {"tp_hit": True, "sl_hit": False}.get(outcome)  # neutral -> null


def build_row(
    *,
    row_id: str,
    source: str,
    schema_version: str,
    symbol: str,
    direction: str,
    signal_ts: datetime,
    horizon_hours: int,
    context: str,
    outcome: str,
    r_multiple: float,
    fees_r: float,
    reach_1r: Optional[bool],
    mfe_r: float,
    mae_r: float,
    bars_to_outcome: int,
    decision: dict,
    news_present: bool,
) -> dict:
    """The single serialisation of a dataset row. ``decision`` is never part of ``context``."""
    return {
        "id": row_id,
        "source": source,
        "schema_version": schema_version,
        "symbol": symbol,
        "direction": direction,
        "signal_ts": _iso(signal_ts),
        "horizon_hours": horizon_hours,
        "context": context,
        "group_id": f"{symbol}:{signal_ts:%Y-%m-%d}",
        "questions": QUESTIONS,
        "labels": {
            "reach_1r": reach_1r,
            "tp_hit": _tp_hit(outcome),
            "outcome": outcome,
            "r_multiple": r_multiple,
            "fees_r": fees_r,
            "net_r": round(r_multiple - fees_r, 6),
            "mfe_r": mfe_r,
            "mae_r": mae_r,
            "bars_to_outcome": bars_to_outcome,
        },
        "decision": decision,
        "news_present": news_present,
    }


def _window(date_from: Optional[date], date_to: Optional[date]) -> tuple[Optional[datetime], Optional[datetime]]:
    lo = datetime(date_from.year, date_from.month, date_from.day) if date_from else None
    hi = datetime(date_to.year, date_to.month, date_to.day) + timedelta(days=1) if date_to else None
    return lo, hi


def _sane(stats: Optional[Counter], entry, stop_loss, take_profit, outcome, mfe_r) -> bool:
    """False for a row whose stop or target equals the entry (broken geometry: never exported). Other categories are only counted."""
    flags = sanity_flags(entry, stop_loss, take_profit, outcome, mfe_r)
    excluded = LEVEL_EQUALS_ENTRY in flags
    if stats is not None:
        for flag in ([LEVEL_EQUALS_ENTRY] if excluded else flags):  # an excluded row is counted once, under its own category
            stats["excluded_" + flag if excluded else flag] += 1
    return not excluded


def live_rows(db, date_from: Optional[date], date_to: Optional[date], stats: Optional[Counter] = None) -> Iterator[tuple[datetime, str, dict]]:
    lo, hi = _window(date_from, date_to)
    q = (
        db.query(TradeSignal, SignalOutcome)
        .join(SignalOutcome, SignalOutcome.signal_id == TradeSignal.id)
        .filter(  # rows labelled before migration 008 have no contract-1.2 label fields and are not exported
            TradeSignal.card_text != None, TradeSignal.signal_ts != None, SignalOutcome.r_multiple != None,  # noqa: E711
            SignalOutcome.taker_notional_r != None,  # noqa: E711
            SignalOutcome.outcome != "unfilled",
        )
    )
    if lo:
        q = q.filter(TradeSignal.signal_ts >= lo)
    if hi:
        q = q.filter(TradeSignal.signal_ts < hi)
    for sig, out in q.order_by(TradeSignal.signal_ts, TradeSignal.id).yield_per(500):
        if not _sane(stats, sig.entry_price, sig.stop_loss, sig.take_profit, out.outcome, out.mfe_r):
            continue
        news, _ = news_for_card(sig.news_snapshot)
        decision = {
            "source": sig.selector_model_version or "none",
            "confidence": sig.confidence_score,
            "approved": sig.status in ("approved", "executed"),
            "reason": sig.reject_reason or "selected",
        }
        yield sig.signal_ts, f"live:{sig.id}", build_row(
            row_id=f"live:{sig.id}", source="live", schema_version=sig.card_schema_version or SCHEMA_VERSION,
            symbol=sig.symbol, direction=sig.direction, signal_ts=sig.signal_ts, horizon_hours=out.horizon_hours or out.window_hours,
            context=sig.card_text, outcome=out.outcome, r_multiple=out.r_multiple, fees_r=out.fees_r, reach_1r=out.reach_1r, mfe_r=out.mfe_r, mae_r=out.mae_r,
            bars_to_outcome=out.bars_to_outcome, decision=decision, news_present=news is not None,
        )


def _is_control(run) -> bool:
    params = run.params or {}
    return bool(params.get("control_run") or (params.get("scanner") or {}).get("direction_override"))


def replay_rows(db, date_from: Optional[date], date_to: Optional[date], run_id: Optional[str], stats: Optional[Counter] = None) -> Iterator[tuple[datetime, str, dict]]:
    lo, hi = _window(date_from, date_to)
    if run_id is None:  # newest finished run that is not a control run
        runs = db.query(ReplayRun).filter(ReplayRun.status == "done").order_by(ReplayRun.started_at.desc()).all()
        latest = next((r for r in runs if not _is_control(r)), None)
        if latest is None:
            return
        run_id = latest.run_id
    else:
        run = db.get(ReplayRun, run_id)
        if run is not None and _is_control(run):
            raise ValueError(f"replay run {run_id} is a control run (direction_override) and cannot be exported")
    q = db.query(ReplayCandidate).filter(ReplayCandidate.run_id == run_id, ReplayCandidate.outcome != None,  # noqa: E711
                                         ReplayCandidate.outcome != "unfilled", ReplayCandidate.taker_notional_r != None)  # noqa: E711
    if lo:
        q = q.filter(ReplayCandidate.signal_ts >= lo)
    if hi:
        q = q.filter(ReplayCandidate.signal_ts < hi)
    for c in q.order_by(ReplayCandidate.signal_ts, ReplayCandidate.symbol).yield_per(500):
        if not _sane(stats, c.entry_price, c.stop_loss, c.take_profit, c.outcome, c.mfe_r):
            continue
        # No decision rule exists before phase 3: say so explicitly (contract deviation, see docs/training/card-v1-notes.md)
        decision = {"source": "none", "confidence": c.confidence, "approved": None, "reason": "no_rule_yet"}
        yield c.signal_ts, f"replay:{c.run_id}:{c.n}", build_row(
            row_id=f"replay:{c.run_id}:{c.n}", source="replay", schema_version=c.card_schema_version, symbol=c.symbol,
            direction=c.direction, signal_ts=c.signal_ts, horizon_hours=c.horizon_hours, context=c.card_text, outcome=c.outcome,
            r_multiple=c.r_multiple, fees_r=c.fees_r, reach_1r=c.reach_1r, mfe_r=c.mfe_r, mae_r=c.mae_r, bars_to_outcome=c.bars_to_outcome, decision=decision,
            news_present=False,
        )


def iter_export(
    source: str = "all",
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    run_id: Optional[str] = None,
    stats: Optional[Counter] = None,
) -> Iterator[str]:
    """JSONL lines, ordered by signal_ts (ties: live before replay, then id)."""
    if source not in ("live", "replay", "all"):
        raise ValueError("source must be live, replay or all")
    with get_db() as db:
        streams = []
        if source in ("live", "all"):
            streams.append(live_rows(db, date_from, date_to, stats))
        if source in ("replay", "all"):
            streams.append(replay_rows(db, date_from, date_to, run_id, stats))
        for _ts, _id, row in heapq.merge(*streams, key=lambda t: (t[0], t[1])):
            yield json.dumps(row, ensure_ascii=False) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--from", dest="date_from", type=date.fromisoformat)
    parser.add_argument("--to", dest="date_to", type=date.fromisoformat)
    parser.add_argument("--source", default="all", choices=["live", "replay", "all"])
    parser.add_argument("--run-id")
    parser.add_argument("--manifest", action="store_true", help="also write <out>.manifest.json (counts, period, sha256, git commit)")
    args = parser.parse_args(argv)
    n = 0
    sha = hashlib.sha256()
    by_source: Counter = Counter()
    by_outcome: Counter = Counter()
    by_reach: Counter = Counter()
    sanity: Counter = Counter()
    first_ts = last_ts = None
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        for line in iter_export(args.source, args.date_from, args.date_to, args.run_id, sanity):
            f.write(line)
            sha.update(line.encode("utf-8"))
            row = json.loads(line)
            n += 1
            by_source[row["source"]] += 1
            by_outcome[f"{row['source']}:{row['labels']['outcome']}"] += 1
            by_reach[{True: "true", False: "false", None: "null"}[row["labels"]["reach_1r"]]] += 1
            first_ts, last_ts = first_ts or row["signal_ts"], row["signal_ts"]
    print(f"{n} rows -> {args.out}", file=sys.stderr)
    if args.manifest:
        manifest = {
            "file": Path(args.out).name,
            "rows": n,
            "rows_by_source": dict(by_source),
            "rows_by_source_outcome": dict(by_outcome),
            "price_sanity": {k: sanity.get(k, 0) for k in ("excluded_level_equals_entry", "tp_hit_zero_mfe", "short_distance")},
            "reach_1r": {k: by_reach.get(k, 0) for k in ("true", "false", "null")},
            "requested": {"from": str(args.date_from) if args.date_from else None, "to": str(args.date_to) if args.date_to else None,
                          "source": args.source},
            "signal_ts_first": first_ts,
            "signal_ts_last": last_ts,
            "replay_run_id": args.run_id or _latest_run_id(),
            "schema_version": SCHEMA_VERSION,
            "dataset_contract": DATASET_CONTRACT,
            "sha256": sha.hexdigest(),
            "trading_bot_commit": _git_commit(),
            "created_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        Path(args.out + ".manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return 0


def _git_commit() -> str:
    try:
        root = Path(__file__).resolve().parents[4]
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def _latest_run_id() -> Optional[str]:
    with get_db() as db:
        runs = db.query(ReplayRun).filter(ReplayRun.status == "done").order_by(ReplayRun.started_at.desc()).all()
        run = next((r for r in runs if not _is_control(r)), None)
        return run.run_id if run else None


if __name__ == "__main__":
    sys.exit(main())
