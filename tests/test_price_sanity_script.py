"""scripts/analysis/price_sanity.py: counts broken price geometry in a run or an export; non-zero exit on the two hard categories."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load():
    import sys

    sys.path.insert(0, str(ROOT / "scripts" / "analysis"))
    spec = importlib.util.spec_from_file_location("price_sanity", ROOT / "scripts" / "analysis" / "price_sanity.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def shard_row(symbol, entry, sl, tp, outcome="sl_hit", mfe=0.5):
    return {"symbol": symbol, "entry_price": entry, "stop_loss": sl, "take_profit": tp, "label": {"outcome": outcome, "mfe_r": mfe}}


def make_run(tmp_path, monkeypatch, rows, run_id="r"):
    d = tmp_path / "runs" / run_id / "shards" / "X"
    d.mkdir(parents=True)
    (d / "2026-01.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setenv("REPLAY_DATA_DIR", str(tmp_path))


def test_clean_run_exits_zero(tmp_path, monkeypatch, capsys):
    make_run(tmp_path, monkeypatch, [shard_row("SOLUSDT", 150.0, 147.0, 156.0)])
    assert load().main(["--run-id", "r"]) == 0
    assert "n=1 tp_hit_zero_mfe=0 level_equals_entry=0 short_distance=0" in capsys.readouterr().out


def test_broken_rows_are_counted_per_category_and_symbol(tmp_path, monkeypatch, capsys):
    make_run(tmp_path, monkeypatch, [
        shard_row("DOGSUSDT", 4.5e-5, 4.4e-5, 4.5e-5, "tp_hit", 0.0),      # target == entry, tp_hit at mfe 0
        shard_row("PEPEUSDT", 0.004, 0.00395, 0.00415),                     # price < 0.01, distances < 1e-4? 5e-5 and 1.5e-4
        shard_row("SOLUSDT", 150.0, 147.0, 156.0),
        shard_row("XUSDT", 1.0, 0.9, 1.0, "unfilled", None),               # unfilled orders are not trades
    ])
    mod = load()
    assert mod.main(["--run-id", "r"]) == 1
    out = capsys.readouterr().out
    assert "n=3 tp_hit_zero_mfe=1 level_equals_entry=1 short_distance=2" in out and "DOGSUSDT=1" in out


def test_jsonl_export_checks_tp_hit_with_zero_mfe(tmp_path):
    rows = [{"symbol": "DOGSUSDT", "labels": {"outcome": "tp_hit", "mfe_r": 0.0}}, {"symbol": "SOLUSDT", "labels": {"outcome": "tp_hit", "mfe_r": 1.0}}]
    path = tmp_path / "d.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    mod = load()
    assert mod.check(mod.jsonl_rows(str(path)))["counts"]["tp_hit_zero_mfe"] == 1 and mod.main(["--jsonl", str(path)]) == 1


def test_levels_on_a_fine_tick_grid_are_not_flagged_as_distorted(tmp_path, monkeypatch, capsys):
    make_run(tmp_path, monkeypatch, [shard_row("DOGSUSDT", 4.468e-05, 4.431e-05, 4.543e-05)])   # more than 6 decimals: not rounded to 6 places
    assert load().main(["--run-id", "r"]) == 0 and "short_distance=0" in capsys.readouterr().out
