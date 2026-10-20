"""CLI:  python -m signal_generator.replay run --from 2026-01-01 --to 2026-10-18 [--symbols A,B] [--workers N] [--config experiments/E01.json]"""

import argparse
import sys
from datetime import date, timedelta, timezone, datetime

from shared.scanner_config import ScannerConfig
from signal_generator.replay.runner import run_replay


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m signal_generator.replay", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="generate and label candidates")
    run.add_argument("--from", dest="date_from", required=True, type=date.fromisoformat)
    run.add_argument("--to", dest="date_to", type=date.fromisoformat, default=None, help="default: yesterday (UTC)")
    run.add_argument("--symbols", default=None, help="comma separated; default: top-N by 30d volume per month")
    run.add_argument("--workers", type=int, default=2, help="processes; this server shares 4 cores with the live stack")
    run.add_argument("--config", default=None, help="ScannerConfig JSON (experiments/*.json); default = E00 behaviour")
    run.add_argument("--run-id", default=None, help="reuse an id to resume an interrupted run")
    run.add_argument("--top-n", type=int, default=50)
    run.add_argument("--data-dir", default=None, help="cache directory (default REPLAY_DATA_DIR)")
    run.add_argument("--no-session-gate", action="store_true", help="also generate candidates in QUIET hours (differs from live)")
    args = parser.parse_args(argv)

    date_to = args.date_to or (datetime.now(timezone.utc).date() - timedelta(days=1))
    run_id = run_replay(
        args.date_from, date_to, run_id=args.run_id,
        symbols=[s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None,
        workers=args.workers, data_dir=args.data_dir, top_n=args.top_n, session_gate=not args.no_session_gate,
        config=ScannerConfig.from_file(args.config) if args.config else None,
    )
    print(run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
