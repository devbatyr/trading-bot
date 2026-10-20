"""Shared loading code for the analysis scripts (replay shards of a run, contract-1.2 JSONL exports).

Import from a script with ``sys.path.insert(0, str(Path(__file__).resolve().parent))`` (works under ``python -I``).
"""
import glob
import json
import os
from pathlib import Path

HOLDOUT_MONTHS = ("2026-09", "2026-10")  # never used for tuning; hidden by readiness.py unless --include-holdout
LEGACY_RUN = "replay-2026-01-01-2026-10-18-full"  # Phase 2 run, the default of the old one-off scripts


def data_dir() -> Path:
    return Path(os.environ.get("REPLAY_DATA_DIR", "~/trading-bot-data/replay")).expanduser()


def run_dir(run_id: str) -> Path:
    return data_dir() / "runs" / run_id


def iter_shards(run_id: str):
    """Every candidate row of a replay run (dicts as written by the replay runner), unordered."""
    for path in sorted(glob.glob(str(run_dir(run_id) / "shards" / "*" / "*.jsonl"))):
        with open(path) as f:
            for line in f:
                yield json.loads(line)


def iter_jsonl(path: str | Path):
    """Rows of a dataset export (contract 1.2)."""
    with open(path) as f:
        for line in f:
            if line.strip():
                yield json.loads(line)
