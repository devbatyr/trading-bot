"""The policy-driven label_outcome with the default policy reproduces the pre-policy implementation exactly."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from datetime import datetime, timezone

SIG = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
SIG_MS = int(SIG.timestamp() * 1000)
BAR = 900_000


def legacy():
    """The implementation of phase 2 (shared.labeling before PositionPolicy), kept verbatim as the reference."""
    path = Path(__file__).parent / "data" / "labeling_phase2_reference.py"
    spec = importlib.util.spec_from_file_location("labeling_phase2_reference", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["labeling_phase2_reference"] = module
    spec.loader.exec_module(module)
    return module


def random_bars(rng, n=16, vol=0.004):
    close = 100 * np.exp(np.cumsum(rng.normal(0, vol, n)))
    open_ = np.concatenate([[100.0], close[:-1]])
    spread = np.abs(rng.normal(0, vol, n)) * close
    return pd.DataFrame({"open_time": [SIG_MS + i * BAR for i in range(n)], "open": open_,
                         "high": np.maximum(open_, close) + spread, "low": np.minimum(open_, close) - spread, "close": close})


@pytest.mark.parametrize("seed", range(6))
def test_default_policy_matches_phase2_labels_on_random_bars(seed):
    from shared.labeling import label_outcome

    ref = legacy()
    rng = np.random.default_rng(seed)
    for _ in range(250):
        bars = random_bars(rng, vol=float(rng.choice([0.001, 0.004, 0.01])))
        direction = "long" if rng.random() < 0.5 else "short"
        sign = 1 if direction == "long" else -1
        risk = float(rng.choice([0.4, 0.8, 1.5, 3.0]))
        rr = float(rng.choice([2.0, 2.5]))
        atr = risk / 1.5
        args = (direction, 100.0, 100.0 - sign * risk, 100.0 + sign * risk * rr, atr, bars, 4, 0.0005, SIG)
        old, new = ref.label_outcome(*args), label_outcome(*args)
        assert old is not None and new is not None
        for field in ("outcome", "r_multiple", "mfe_r", "mae_r", "bars_to_outcome", "horizon_hours", "ambiguous_bar", "fees_r",
                      "reach_1r", "taker_fills", "maker_fills", "taker_notional_r", "maker_notional_r"):
            assert getattr(new, field) == getattr(old, field), (field, args, old, new)
