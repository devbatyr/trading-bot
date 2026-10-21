"""Price-geometry sanity check of a replay run or a dataset export.

  python scripts/analysis/price_sanity.py --run-id E04-v1
  python scripts/analysis/price_sanity.py --jsonl dataset.jsonl     # exports carry no levels: only tp_hit with mfe_r == 0 is visible

Counts rows with: tp_hit while mfe_r == 0; stop_loss or take_profit equal to the entry; price < 0.01 and a stop/target
distance below 100e-6 (6-decimal rounding changed it by more than 0.5 %). Exit code 1 when either of the first two is non-empty.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import iter_jsonl, iter_shards  # noqa: E402

from shared.price import LEVEL_EQUALS_ENTRY, SHORT_DISTANCE, TP_HIT_ZERO_MFE, sanity_flags  # noqa: E402

CATEGORIES = (TP_HIT_ZERO_MFE, LEVEL_EQUALS_ENTRY, SHORT_DISTANCE)
FAILING = (TP_HIT_ZERO_MFE, LEVEL_EQUALS_ENTRY)


def run_rows(run_id: str):
    for d in iter_shards(run_id):
        lab = d.get("label") or {}
        yield d["symbol"], d["entry_price"], d["stop_loss"], d["take_profit"], lab.get("outcome"), lab.get("mfe_r"), lab.get("outcome") != "unfilled"


def jsonl_rows(path: str):
    for r in iter_jsonl(path):
        yield r["symbol"], None, None, None, r["labels"]["outcome"], r["labels"]["mfe_r"], True


def check(rows) -> dict:
    """{"n": rows, "counts": {category: n}, "symbols": {category: {symbol: n}}} (unfilled orders are not trades: excluded from n)."""
    counts, symbols, n = Counter(), defaultdict(Counter), 0
    for symbol, entry, sl, tp, outcome, mfe, filled in rows:
        if not filled:
            continue
        n += 1
        for flag in sanity_flags(entry, sl, tp, outcome, mfe):
            counts[flag] += 1
            symbols[flag][symbol] += 1
    return {"n": n, "counts": {c: counts.get(c, 0) for c in CATEGORIES}, "symbols": {c: dict(symbols[c]) for c in CATEGORIES if symbols[c]}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--run-id", action="append", help="replay run under REPLAY_DATA_DIR (repeatable)")
    src.add_argument("--jsonl")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    sources = [(r, run_rows(r)) for r in args.run_id] if args.run_id else [(args.jsonl, jsonl_rows(args.jsonl))]
    failed = False
    out = {}
    for name, rows in sources:
        res = out[name] = check(rows)
        failed |= any(res["counts"][c] for c in FAILING)
    if args.json:
        print(json.dumps(out, indent=1))
    else:
        for name, res in out.items():
            print(f"{name}: n={res['n']} " + " ".join(f"{c}={res['counts'][c]}" for c in CATEGORIES))
            for c, syms in res["symbols"].items():
                print(f"  {c}: " + ", ".join(f"{s}={k}" for s, k in sorted(syms.items(), key=lambda x: -x[1])[:10]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
