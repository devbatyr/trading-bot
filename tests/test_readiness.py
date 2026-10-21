"""scripts/analysis/readiness.py on synthetic runs: perfect feature -> AUC ~1, noise -> ~0.5, groups, holdout, slippage."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "analysis"))

import readiness  # noqa: E402

MONTHS = [f"2026-{m:02d}" for m in range(1, 11)]


def make_row(rng, ts, symbol, informative):
    reach = bool(rng.random() < 0.5)
    adx = (10.0 if reach else 50.0) + rng.normal(0, 1) if informative else float(rng.normal(30, 10))
    r = 0.8 if reach else -1.0
    return {
        "symbol": symbol, "direction": "long", "signal_ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "entry_price": 100.0, "stop_loss": 99.0,
        "take_profit": 102.0, "risk_reward_ratio": 2.0, "confidence": 80.0, "technical_score": 80.0, "card_schema_version": "card_v1",
        "card_inputs": {"adx": adx, "rsi": 55.0, "rsi_6_ago": 50.0, "atr_pct": 1.0, "confluences": ["a", "b"], "ema_alignment": "bullish"},
        "card_text": "x",
        "label": {"outcome": "tp_hit" if reach else "sl_hit", "r_multiple": r, "mfe_r": 1.2 if reach else 0.1, "mae_r": -0.2, "bars_to_outcome": 3,
                  "horizon_hours": 4, "ambiguous_bar": False, "fees_r": 0.2, "reach_1r": reach, "taker_fills": 2, "maker_fills": 0,
                  "taker_notional_r": 150.0, "maker_notional_r": 0.0},
    }


def write_run(root, run_id, informative, per_month=360, seed=1):
    rng = np.random.default_rng(seed)
    shard_dir = root / "runs" / run_id / "shards"
    for i, month in enumerate(MONTHS):
        start = datetime(2026, i + 1, 1, tzinfo=timezone.utc)
        sym = f"S{i % 5}USDT"
        rows = [make_row(rng, start + timedelta(minutes=45 * k), f"S{k % 6}USDT", informative) for k in range(per_month)]
        (shard_dir / sym).mkdir(parents=True, exist_ok=True)
        with (shard_dir / sym / f"{month}.jsonl").open("w") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
    (root / "runs" / run_id / "meta.json").write_text(json.dumps({"run_id": run_id, "code_version": "abc", "settings": {"scanner": {"min_atr_pct": 0.5}}}))


@pytest.fixture(autouse=True)
def short_period(monkeypatch):
    """The synthetic runs span 2026-01..10: use the 8-month split of the first experiments instead of the 32-month defaults."""
    monkeypatch.setattr(readiness, "TRAIN_MONTHS", ("2026-01", "2026-06"))
    monkeypatch.setattr(readiness, "TEST_MONTHS", ("2026-07", "2026-08"))


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_DATA_DIR", str(tmp_path))
    return tmp_path


def run_cli(args, capsys):
    assert readiness.main(args) == 0
    return capsys.readouterr()


def test_perfect_feature_gives_auc_near_one_and_noise_near_half(data_dir):
    write_run(data_dir, "perfect", informative=True)
    write_run(data_dir, "noise", informative=False, seed=2)
    perfect = readiness.readiness(readiness.drop_holdout(readiness.load_run("perfect"), False))
    noise = readiness.readiness(readiness.drop_holdout(readiness.load_run("noise"), False))
    for model in ("logistic", "gboost"):
        assert perfect[model]["auc"] > 0.97
        assert abs(noise[model]["auc"] - 0.5) < 0.06
    assert perfect["ready"] and not noise["ready"]
    assert perfect["logistic"]["net_r_top20"] > perfect["logistic"]["net_r_bottom20"]


def test_a_group_is_never_on_both_sides_of_the_split():
    import pandas as pd

    cut = pd.Timestamp("2026-07-01 12:00", tz="UTC")
    ts = pd.to_datetime(["2026-06-30 10:00", "2026-07-01 03:00", "2026-07-01 13:00", "2026-07-01 18:00", "2026-07-02 09:00"], utc=True)
    df = pd.DataFrame({"ts": ts, "symbol": ["A", "A", "A", "B", "A"]})
    df["group_id"] = df["symbol"] + ":" + df["ts"].dt.strftime("%Y-%m-%d")
    train, test, dropped, embargoed = readiness.split_by_time(df, pd.Timestamp("2026-01-01", tz="UTC"), cut, cut, pd.Timestamp("2026-09-01", tz="UTC"))
    assert set(df.loc[train, "group_id"]).isdisjoint(set(df.loc[test, "group_id"]))
    assert dropped == 1  # A:2026-07-01 13:00 shares its group with the train row at 03:00
    assert list(df.loc[test, "symbol"] + df.loc[test, "ts"].dt.strftime(":%d-%H")) == ["B:01-18", "A:02-09"]


def test_holdout_months_never_appear_without_the_flag(data_dir, capsys):
    write_run(data_dir, "r1", informative=True)
    out = run_cli(["--run-id", "r1"], capsys)
    months_printed = lambda text: {ln[:7] for ln in text.splitlines() if ln[:5] == "2026-"}  # table rows start with the month
    assert months_printed(out.out) == set(MONTHS[:8]) and "HOLDOUT" not in out.out and out.err == ""
    saved = json.loads((data_dir / "runs" / "r1" / "readiness.json").read_text())
    assert [m["month"] for m in saved["monthly"]] == MONTHS[:8] and saved["holdout_included"] is False
    assert "min_atr_pct=0.5" in out.out and "| E?? |" in out.out  # the journal row names the changed fields

    out = run_cli(["--run-id", "r1", "--include-holdout"], capsys)
    assert months_printed(out.out) == set(MONTHS) and "HOLDOUT" in out.out and "--include-holdout" in out.err


def test_net_r_with_slippage_is_recomputed_from_notionals_and_monthly_numbers(data_dir):
    write_run(data_dir, "r2", informative=True, per_month=360)
    df = readiness.drop_holdout(readiness.load_run("r2"), False)
    table = readiness.monthly_table(df)
    assert [m["month"] for m in table] == MONTHS[:8]
    first = table[0]
    assert first["n"] == 360
    assert first["net_r"] == pytest.approx(first["gross_r"] - 0.2)
    assert first["net_r_slip"] == pytest.approx(first["net_r"] - 0.0003 * 150.0)  # 0.045 R extra on a 150R notional
    eco = readiness.economics(table, df)
    assert eco["months"] == 8 and eco["n"] == 8 * 360


def test_unfilled_limits_are_counted_but_not_traded():
    import pandas as pd

    df = pd.DataFrame({
        "month": ["2026-02"] * 4, "outcome": ["tp_hit", "sl_hit", "unfilled", "unfilled"], "r": [1.0, -1.0, 0.0, 0.0],
        "net_r": [0.8, -1.2, 0.0, 0.0], "net_r_slip": [0.7, -1.3, 0.0, 0.0], "reach_1r": [True, False, None, None],
    })
    row = readiness.monthly_table(df)[0]
    assert row["n"] == 2 and row["share_unfilled"] == 0.5 and row["share_pos"] == 0.5 and row["share_reach_1r"] == 0.5


def test_jsonl_input_gives_monthly_table_without_the_criterion(data_dir, tmp_path, capsys):
    rng = np.random.default_rng(3)
    path = tmp_path / "ds.jsonl"
    with path.open("w") as f:
        for k in range(50):
            row = make_row(rng, datetime(2026, 3, 1, tzinfo=timezone.utc) + timedelta(hours=k), "AAAUSDT", True)
            f.write(json.dumps({"symbol": row["symbol"], "signal_ts": row["signal_ts"], "labels": {
                "outcome": row["label"]["outcome"], "r_multiple": row["label"]["r_multiple"], "fees_r": 0.2, "reach_1r": row["label"]["reach_1r"]}}) + "\n")
    out = run_cli(["--jsonl", str(path)], capsys)
    assert "2026-03" in out.out and "пропущен" in out.out


def test_embargo_drops_train_rows_whose_label_window_reaches_into_test():
    import pandas as pd

    ts = pd.to_datetime(["2026-06-29 23:00", "2026-06-30 07:00", "2026-06-30 21:00", "2026-07-01 05:00"], utc=True)
    df = pd.DataFrame({"ts": ts, "symbol": ["A", "B", "C", "D"]})
    df["group_id"] = df["symbol"] + ":" + df["ts"].dt.strftime("%Y-%m-%d")
    t = lambda s: pd.Timestamp(s, tz="UTC")
    train, test, _, embargoed = readiness.split_by_time(df, t("2026-01-01"), t("2026-07-01"), t("2026-07-01"), t("2026-09-01"), horizon_hours=12)
    assert embargoed == 1 and list(df.loc[train, "symbol"]) == ["A", "B"]  # C closes at 09:00 on 07-01 > test start
    assert list(df.loc[test, "symbol"]) == ["D"]
    _, _, _, none = readiness.split_by_time(df, t("2026-01-01"), t("2026-07-01"), t("2026-07-01"), t("2026-09-01"), horizon_hours=1)
    assert none == 0


def test_criterion_uses_net_r_with_slippage_when_available(data_dir):
    write_run(data_dir, "r3", informative=True)
    df = readiness.drop_holdout(readiness.load_run("r3"), False)
    assert readiness.readiness(df)["net_col"] == "net_r_slip"
    df["net_r_slip"] = np.nan  # a run labelled before migration 008 has no notionals
    assert readiness.readiness(df)["net_col"] == "net_r"


def test_control_comparison_table_and_positive_month_count(data_dir, capsys):
    write_run(data_dir, "exp", informative=True, seed=1)
    write_run(data_dir, "ctl", informative=False, seed=2)
    out = run_cli(["--run-id", "exp", "--control", "ctl"], capsys).out
    assert "Эксперимент - контроль (ctl)" in out and "Месяцев с разницей > 0" in out
    saved = json.loads((data_dir / "runs" / "exp" / "readiness.json").read_text())
    cmp = saved["control_comparison"]
    assert [m["month"] for m in cmp["months"]] == MONTHS[:8] and cmp["months_total"] == 8
    m0 = cmp["months"][0]
    assert m0["d_gross"] == pytest.approx(m0["gross_exp"] - m0["gross_ctl"]) and 0 <= cmp["months_gross_positive"] <= 8
    assert "2026-09" not in json.dumps(cmp)  # holdout stays out of the comparison


def test_month_stats_t_statistic_matches_the_formula():
    st = readiness.month_stats([0.1, 0.2, 0.3, 0.4])
    assert st["n"] == 4 and st["mean"] == pytest.approx(0.25)
    sd = np.std([0.1, 0.2, 0.3, 0.4], ddof=1)
    assert st["sd"] == pytest.approx(sd) and st["t"] == pytest.approx(0.25 / (sd / 2))


def test_month_stats_edge_cases():
    assert readiness.month_stats([]) == {"n": 0, "mean": None, "sd": None, "t": None}
    one = readiness.month_stats([0.3])
    assert one["n"] == 1 and one["mean"] == 0.3 and one["sd"] is None and one["t"] is None
    flat = readiness.month_stats([0.2, 0.2, 0.2])
    assert flat["sd"] == 0 and flat["t"] is None                              # zero spread: t undefined, not infinite
    assert readiness.month_stats([None, float("nan"), 1.0, 3.0])["n"] == 2   # missing months are not blocks
    assert readiness.month_stats([-0.1, -0.2, -0.3])["t"] < 0


def test_blocks_are_in_the_report_and_json(data_dir, capsys):
    write_run(data_dir, "exp", informative=True, seed=1)
    write_run(data_dir, "ctl", informative=False, seed=2)
    out = run_cli(["--run-id", "exp", "--control", "ctl"], capsys).out
    assert "Месяцы как блоки, net+slip: N=8" in out and "Разность эксперимент - контроль, gross: N=8" in out and "t = " in out
    saved = json.loads((data_dir / "runs" / "exp" / "readiness.json").read_text())
    nets = [m["net_r_slip"] for m in saved["monthly"] if not m["holdout"]]
    assert saved["economics"]["blocks_net_slip"]["mean"] == pytest.approx(np.mean(nets)) and saved["economics"]["blocks_net_slip"]["n"] == 8
    d = [m["d_net_slip"] for m in saved["control_comparison"]["months"]]
    b = saved["control_comparison"]["blocks_d_net_slip"]
    assert b["n"] == 8 and b["t"] == pytest.approx(np.mean(d) / (np.std(d, ddof=1) / np.sqrt(8)))


def test_train_and_test_months_are_configurable(data_dir, capsys):
    write_run(data_dir, "exp", informative=True, seed=1)
    run_cli(["--run-id", "exp", "--train", "2026-01..2026-04", "--test", "2026-05..2026-08"], capsys)
    ready = json.loads((data_dir / "runs" / "exp" / "readiness.json").read_text())["readiness"]
    assert ready["train"] == ["2026-01", "2026-04"] and ready["test"] == ["2026-05", "2026-08"] and list(ready["test_month_counts"]) == ["2026-05", "2026-06", "2026-07", "2026-08"]


def test_default_split_is_the_32_month_one():
    importlib_reload = __import__("importlib").reload
    importlib_reload(readiness)
    assert readiness.TRAIN_MONTHS == ("2024-01", "2025-08") and readiness.TEST_MONTHS == ("2025-09", "2026-08")
