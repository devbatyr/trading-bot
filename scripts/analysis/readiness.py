"""Data-readiness criterion (ROADMAP section 5) and the experiments-journal row for one replay run or one export.

    python -I scripts/analysis/readiness.py --run-id E00-baseline-v2 [--journal-id E00b] [--changes "..."] [--hypothesis "..."]
    python -I scripts/analysis/readiness.py --jsonl dataset_..._v1.jsonl      # monthly table + economics only (no features)

Prints: the monthly table (n, gross R, net R with / without extra 0.03 % slippage, share R>0, share reach_1r, share of
unfilled limit entries), the economics, the criterion (logistic regression AND gradient boosting, fixed seed, no tuning,
target reach_1r, strict time split, no group_id on both sides) and one journal row. With --run-id it also writes
<REPLAY_DATA_DIR>/runs/<run_id>/readiness.json.

The holdout months (2026-09, 2026-10) are dropped right after loading: without --include-holdout no number about them
is computed or printed. Net R with extra slippage is recomputed from the stored taker notionals (no replay needed).
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd

from common import HOLDOUT_MONTHS, iter_jsonl, iter_shards, run_dir

EXTRA_SLIPPAGE = 0.0003  # 0.03 % of notional on every taker fill, on top of what the label already charged
SEED = 0
AUC_THRESHOLD = 0.56
MIN_CARDS_PER_TEST_MONTH = 300
TRAIN_MONTHS = ("2024-01", "2025-08")  # inclusive; defaults of the 32-month period (ROADMAP 2.2), override with --train / --test
TEST_MONTHS = ("2025-09", "2026-08")

NUMERIC = ["adx", "rsi", "macd_hist", "macd_hist_prev", "stoch_rsi", "atr_pct", "atr_percentile", "volume_ratio", "funding_rate",
           "oi_change_4h_pct", "liq_short_share_pct", "btc_corr", "technical_score", "risk_reward"]
CATEGORICAL = ["direction", "ema_alignment", "htf_1h", "htf_4h", "adx_regime", "bb_state", "obv_trend", "structure_state", "bos", "choch",
               "btc_trend_15m", "btc_trend_1h", "btc_alignment", "session_mode", "btc_corr_label"]


# ---- loading ------------------------------------------------------------------------------------------------------

def _frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df["month"] = df["ts"].dt.strftime("%Y-%m")
    df["group_id"] = df["symbol"] + ":" + df["ts"].dt.strftime("%Y-%m-%d")
    return df


def _reach_proxy(lab: dict):
    """reach_1r for runs labelled before migration 008: MFE >= 1R, else stopped out, else unknown."""
    return True if lab["mfe_r"] >= 1 else (False if lab["outcome"] == "sl_hit" else None)


def load_run(run_id: str) -> pd.DataFrame:
    """One row per candidate with a label; structured features are the stored card_inputs (no text parsing)."""
    rows = []
    for d in iter_shards(run_id):
        lab = d.get("label")
        if not lab:
            continue
        ci = d["card_inputs"]
        row = {
            "symbol": d["symbol"], "ts": d["signal_ts"], "outcome": lab["outcome"], "r": lab["r_multiple"], "fees_r": lab.get("fees_r") or 0.0,
            "reach_1r": lab["reach_1r"] if "reach_1r" in lab else _reach_proxy(lab),  # pre-008 runs: proxy
            "reach_1r_proxy": "reach_1r" not in lab,
            "taker_notional_r": lab.get("taker_notional_r"),
            "sl_pct": abs(d["entry_price"] - d["stop_loss"]) / d["entry_price"] * 100,
            "confluence_count": len(ci.get("confluences") or []),
            "rsi_delta": None if ci.get("rsi") is None or ci.get("rsi_6_ago") is None else ci["rsi"] - ci["rsi_6_ago"],
            "log_quote_volume": np.log10(ci["quote_volume_24h"]) if ci.get("quote_volume_24h") else None,
            "log_liq_total": np.log1p(ci["liq_total_usd"]) if ci.get("liq_total_usd") is not None else None,
        }
        row["technical_score"] = d.get("technical_score")
        row["risk_reward"] = d.get("risk_reward_ratio")
        row["direction"] = d["direction"]
        for k in NUMERIC:
            row.setdefault(k, ci.get(k))
        for k in CATEGORICAL:
            row.setdefault(k, None if ci.get(k) is None else str(ci.get(k)))
        rows.append(row)
    df = _frame(rows)
    df["net_r"] = df["r"] - df["fees_r"]
    df["net_r_slip"] = df["net_r"] - EXTRA_SLIPPAGE * df["taker_notional_r"]  # NaN when the run predates migration 008
    df["sl_atr"] = df["sl_pct"] / df["atr_pct"]
    df["hour"], df["dow"] = df["ts"].dt.hour, df["ts"].dt.dayofweek
    return df.sort_values(["ts", "symbol"]).reset_index(drop=True)


def load_jsonl(path: str) -> pd.DataFrame:
    """Contract-1.2 export: gross/net R and reach_1r only (the export carries no structured features or notionals)."""
    rows = []
    for d in iter_jsonl(path):
        lab = d["labels"]
        rows.append({"symbol": d["symbol"], "ts": d["signal_ts"], "outcome": lab["outcome"], "r": lab["r_multiple"], "fees_r": lab["fees_r"],
                     "reach_1r": lab["reach_1r"], "reach_1r_proxy": False, "taker_notional_r": None})
    df = _frame(rows)
    df["net_r"] = df["r"] - df["fees_r"]
    df["net_r_slip"] = np.nan
    return df.sort_values(["ts", "symbol"]).reset_index(drop=True)


def drop_holdout(df: pd.DataFrame, include: bool) -> pd.DataFrame:
    return df if include else df[~df["month"].isin(HOLDOUT_MONTHS)].reset_index(drop=True)


# ---- monthly table and economics ----------------------------------------------------------------------------------

def monthly_table(df: pd.DataFrame) -> list[dict]:
    """Per month: trades (filled), gross R, net R without / with extra slippage, share R>0, share reach_1r, unfilled share."""
    out = []
    for month, g in df.groupby("month"):
        filled = g[g["outcome"] != "unfilled"]
        known = filled["reach_1r"].dropna()
        out.append({
            "month": month, "holdout": month in HOLDOUT_MONTHS, "n": int(len(filled)),
            "gross_r": float(filled["r"].mean()) if len(filled) else None,
            "net_r": float(filled["net_r"].mean()) if len(filled) else None,
            "net_r_slip": float(filled["net_r_slip"].mean()) if len(filled) and filled["net_r_slip"].notna().any() else None,
            "share_pos": float((filled["r"] > 0).mean()) if len(filled) else None,
            "share_reach_1r": float(known.astype(bool).mean()) if len(known) else None,
            "share_unfilled": float((g["outcome"] == "unfilled").mean()),
        })
    return out


def month_stats(values) -> dict:
    """Months as blocks: mean of the monthly values, their standard deviation (ddof=1), N and t = mean / (sd / sqrt(N)).
    t is None when it is undefined (N < 2 or zero spread)."""
    v = np.array([x for x in values if x is not None and not np.isnan(x)], dtype=float)
    n = int(len(v))
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "t": None}
    mean = float(v.mean())
    sd = float(v.std(ddof=1)) if n > 1 else None
    if sd is not None and sd < 1e-12:  # float noise of identical values
        sd = 0.0
    t = mean / (sd / np.sqrt(n)) if sd else None
    return {"n": n, "mean": mean, "sd": sd, "t": None if t is None else float(t)}


def economics(table: list[dict], df: pd.DataFrame) -> dict:
    months = [m for m in table if not m["holdout"]]
    filled = df[(df["outcome"] != "unfilled") & ~df["month"].isin(HOLDOUT_MONTHS)]
    slip = [m["net_r_slip"] for m in months if m["net_r_slip"] is not None]
    return {
        "months": len(months), "months_net_positive": sum(1 for m in months if m["net_r"] is not None and m["net_r"] > 0),
        "months_net_slip_positive": sum(1 for v in slip if v > 0) if slip else None,
        "mean_net_r": float(filled["net_r"].mean()) if len(filled) else None,
        "mean_net_r_slip": float(filled["net_r_slip"].mean()) if filled["net_r_slip"].notna().any() else None,
        "mean_gross_r": float(filled["r"].mean()) if len(filled) else None,
        "blocks_gross": month_stats([m["gross_r"] for m in months]), "blocks_net_slip": month_stats(slip),
        "n": int(len(filled)), "share_pos": float((filled["r"] > 0).mean()) if len(filled) else None,
        "share_reach_1r": float(filled["reach_1r"].dropna().astype(bool).mean()) if filled["reach_1r"].notna().any() else None,
    }


def control_comparison(df: pd.DataFrame, control: pd.DataFrame) -> dict:
    """Per month experiment - control (gross R and net R with extra slippage, filled trades) and the months with a positive difference."""
    def monthly(d):
        f = d[d["outcome"] != "unfilled"]
        return f.groupby("month").agg(n=("r", "size"), gross=("r", "mean"), net_slip=("net_r_slip", "mean"))

    e, c = monthly(df), monthly(control)
    t = e.join(c, how="inner", lsuffix="_exp", rsuffix="_ctl")
    t["d_gross"], t["d_net_slip"] = t["gross_exp"] - t["gross_ctl"], t["net_slip_exp"] - t["net_slip_ctl"]
    total = lambda d, col: float(d[d["outcome"] != "unfilled"][col].mean())
    rows = [{"month": m, **{k: (None if pd.isna(v) else float(v)) for k, v in r.items()}} for m, r in t.iterrows()]
    return {
        "months": rows,
        "total": {"gross_exp": total(df, "r"), "gross_ctl": total(control, "r"),
                  "net_slip_exp": total(df, "net_r_slip"), "net_slip_ctl": total(control, "net_r_slip")},
        "blocks_d_gross": month_stats(list(t["d_gross"])), "blocks_d_net_slip": month_stats(list(t["d_net_slip"])),
        "months_gross_positive": int((t["d_gross"] > 0).sum()), "months_net_slip_positive": int((t["d_net_slip"] > 0).sum()), "months_total": int(len(t)),
    }


def print_blocks(label: str, b: dict) -> None:
    """Months as blocks: N, mean, sd, t (|t| >= 2.0 is the ROADMAP 2.2 bar)."""
    print(f"  {label}: N={b['n']} мес., среднее по месяцам {_num(b['mean'])}, sd {_num(b['sd'])}, t = {_num(b['t'], 2)}")


def print_control(cmp: dict, control_id: str) -> None:
    print(f"\nЭксперимент - контроль ({control_id}), исполненные сделки:")
    print("Месяц     n_эксп  n_контр  gross_эксп  gross_контр  разн.gross  net+slip_эксп  net+slip_контр  разн.net+slip")
    for m in cmp["months"]:
        print(f"{m['month']}  {int(m['n_exp']):6d}  {int(m['n_ctl']):7d}  {_num(m['gross_exp']):>10}  {_num(m['gross_ctl']):>11}  {_num(m['d_gross']):>10}  "
              f"{_num(m['net_slip_exp']):>13}  {_num(m['net_slip_ctl']):>14}  {_num(m['d_net_slip']):>13}")
    t = cmp["total"]
    print(f"Всего: gross {_num(t['gross_exp'])} против {_num(t['gross_ctl'])} (разн. {_num(t['gross_exp'] - t['gross_ctl'])}); "
          f"net+slip {_num(t['net_slip_exp'])} против {_num(t['net_slip_ctl'])} (разн. {_num(t['net_slip_exp'] - t['net_slip_ctl'])})")
    print(f"Месяцев с разницей > 0: gross {cmp['months_gross_positive']} из {cmp['months_total']}, net+slip {cmp['months_net_slip_positive']} из {cmp['months_total']}")
    print_blocks("Разность эксперимент - контроль, gross", cmp["blocks_d_gross"])
    print_blocks("Разность эксперимент - контроль, net+slip", cmp["blocks_d_net_slip"])


# ---- readiness criterion --------------------------------------------------------------------------------------------

def feature_matrix(df: pd.DataFrame) -> pd.DataFrame:
    """Structured card features (+ time of day / weekday, known at signal time). No symbol, no group_id, no decision fields."""
    num = [c for c in NUMERIC + ["sl_pct", "sl_atr", "confluence_count", "rsi_delta", "log_quote_volume", "log_liq_total", "hour", "dow"] if c in df]
    X = df[num].astype(float)
    cats = [c for c in CATEGORICAL if c in df and df[c].notna().any()]
    dummies = pd.get_dummies(df[cats].fillna("na"), dtype=float) if cats else pd.DataFrame(index=df.index)
    return pd.concat([X, dummies], axis=1)


def split_by_time(df: pd.DataFrame, train_start, train_end, test_start, test_end, horizon_hours: float = 0.0):
    """Boolean masks (train: [train_start, train_end), test: [test_start, test_end)), the number of test rows dropped
    because their group_id also occurs in train (a group is never on both sides), and the number of train rows dropped
    by the embargo: a train label window (signal_ts + horizon) must end before test_start."""
    train = (df["ts"] >= train_start) & (df["ts"] < train_end)
    embargoed = train & (df["ts"] + pd.Timedelta(hours=horizon_hours) >= test_start)
    train = train & ~embargoed
    test = (df["ts"] >= test_start) & (df["ts"] < test_end)
    shared = test & df["group_id"].isin(set(df.loc[train, "group_id"]))
    return train, test & ~shared, int(shared.sum()), int(embargoed.sum())


def month_bounds(first: str, last: str):
    start = pd.Timestamp(first + "-01", tz="UTC")
    end = pd.Timestamp(last + "-01", tz="UTC") + pd.offsets.MonthBegin(1)
    return start, end


def _models():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return {
        "logistic": make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=2000, random_state=SEED)),
        "gboost": HistGradientBoostingClassifier(random_state=SEED),
    }


def evaluate_models(df: pd.DataFrame, X: pd.DataFrame, train: pd.Series, test: pd.Series, net_col: str | None = None) -> dict:
    """Fit both models on train (reach_1r known), score test; AUC and net R of the top / bottom 20 % by score."""
    from sklearn.metrics import roc_auc_score

    tr = train & df["reach_1r"].notna()
    te = test & df["reach_1r"].notna()
    if net_col is None:  # judged with extra slippage when the run has the notionals, else without
        net_col = "net_r_slip" if df.loc[te, "net_r_slip"].notna().all() and te.any() else "net_r"
    out = {"n_train": int(tr.sum()), "n_test": int(te.sum()), "net_col": net_col}
    y_tr, y_te = df.loc[tr, "reach_1r"].astype(int), df.loc[te, "reach_1r"].astype(int)
    if tr.sum() < 50 or te.sum() < 50 or y_tr.nunique() < 2 or y_te.nunique() < 2:
        return {**out, "error": "not enough labelled rows in train/test"}
    X = X.loc[:, X[tr].notna().any()]  # a column that is empty in train (e.g. liquidations in replay) carries nothing; sklearn's binning fails on it
    test_mean = float(df.loc[te, net_col].mean())
    for name, model in _models().items():
        model.fit(X[tr], y_tr)
        score = model.predict_proba(X[te])[:, 1]
        s = pd.Series(score, index=df.index[te])
        net = df.loc[te, net_col]
        top, bottom = net[s >= s.quantile(0.8)], net[s <= s.quantile(0.2)]
        out[name] = {
            "auc": float(roc_auc_score(y_te, score)), "net_r_top20": float(top.mean()), "net_r_bottom20": float(bottom.mean()),
            "n_top20": int(len(top)), "n_bottom20": int(len(bottom)), "net_r_test_mean": test_mean,
            "passes": bool(roc_auc_score(y_te, score) >= AUC_THRESHOLD and top.mean() > 0 and bottom.mean() < test_mean),
        }
    return out


def readiness(df: pd.DataFrame, horizon_hours: float = 4.0, train_months=None, test_months_range=None) -> dict:
    """The section-5 criterion on the non-holdout rows of ``df`` (needs structured features).
    ``train_months`` / ``test_months_range``: inclusive ("YYYY-MM", "YYYY-MM") pairs, defaults TRAIN_MONTHS / TEST_MONTHS."""
    train_months, test_months_range = train_months or TRAIN_MONTHS, test_months_range or TEST_MONTHS
    train_start, train_end = month_bounds(*train_months)
    test_start, test_end = month_bounds(*test_months_range)
    train, test, dropped, embargoed = split_by_time(df, train_start, train_end, test_start, test_end, horizon_hours)
    test_months = {m: int((test & (df["month"] == m)).sum()) for m in pd.period_range(test_months_range[0], test_months_range[1], freq="M").strftime("%Y-%m")}
    res = evaluate_models(df, feature_matrix(df), train, test)
    res["test_month_counts"] = test_months
    res["months_enough_cards"] = all(n >= MIN_CARDS_PER_TEST_MONTH for n in test_months.values())
    res["groups_dropped_from_test"] = dropped
    res["train_dropped_by_embargo"] = embargoed
    res["horizon_hours"] = horizon_hours
    res["ready"] = bool(res["months_enough_cards"] and any(res.get(m, {}).get("passes") for m in ("logistic", "gboost")))
    res["train"], res["test"] = list(train_months), list(test_months_range)
    res["reach_1r_proxy"] = bool(df["reach_1r_proxy"].any())
    return res


# ---- journal row ------------------------------------------------------------------------------------------------------

def _pct(x):
    return "—" if x is None else f"{x * 100:.1f} %"


def _num(x, digits=3):
    return "—" if x is None else f"{x:.{digits}f}".replace("-", "−")


def journal_row(journal_id: str, date: str, hypothesis: str, changes: str, eco: dict, ready: dict | None) -> str:
    aucs = {m: ready[m]["auc"] for m in ("logistic", "gboost") if ready and m in ready}
    auc_cell = _num(max(aucs.values())) if aucs else "—"
    if ready is None:
        verdict = "критерий не оценивался (нет структурированных признаков)"
    elif "error" in ready:
        verdict = f"критерий не оценён: {ready['error']}"
    else:
        verdict = (f"критерий {'выполнен' if ready['ready'] else 'НЕ выполнен'} (логистика {_num(aucs['logistic'])}, бустинг {_num(aucs['gboost'])}"
                   f"{'' if ready['months_enough_cards'] else '; в месяце теста < 300 карточек'})")
    n = f"{eco['n']:,}".replace(",", " ")
    return (f"| {journal_id} | {date} | {hypothesis} | {changes} | {n} | {_num(eco['mean_gross_r'])} | {_num(eco['mean_net_r'])} | "
            f"{eco['months_net_positive']} / {eco['months']} | {_pct(eco['share_pos'])} | {_pct(eco['share_reach_1r'])} | {auc_cell} | {verdict} |")


def changes_vs_default(settings: dict) -> str:
    from shared.scanner_config import ScannerConfig

    cur, default = ScannerConfig.from_dict(settings["scanner"]).to_dict(), ScannerConfig().to_dict()
    diff = [f"{k}={cur[k]}" for k in cur if k != "experiment_id" and cur[k] != default[k]]
    return ", ".join(diff) if diff else "без изменений (конфигурация по умолчанию)"


# ---- output -----------------------------------------------------------------------------------------------------------

def print_report(table, eco, ready, include_holdout):
    print("\nМесяц     n      R до ком.  net_r    net_r+0.03%  доля R>0  reach_1r  неисп.лимитов")
    for m in table:
        tag = "  <- HOLDOUT" if m["holdout"] else ""
        print(f"{m['month']}  {m['n']:6d}  {_num(m['gross_r']):>8}  {_num(m['net_r']):>7}  {_num(m['net_r_slip']):>10}  "
              f"{_pct(m['share_pos']):>8}  {_pct(m['share_reach_1r']):>8}  {_pct(m['share_unfilled']):>8}{tag}")
    print(f"\nЭкономика (без отложенных месяцев): месяцев net_r > 0: {eco['months_net_positive']} из {eco['months']}; "
          f"средний net_r на сделку {_num(eco['mean_net_r'])}; с проскальзыванием 0.03 %: {_num(eco['mean_net_r_slip'])} "
          f"(месяцев > 0: {eco['months_net_slip_positive'] if eco['months_net_slip_positive'] is not None else '—'})")
    print_blocks("Месяцы как блоки, gross", eco["blocks_gross"])
    print_blocks("Месяцы как блоки, net+slip", eco["blocks_net_slip"])
    if ready is None:
        print("\nКритерий готовности: пропущен (экспорт JSONL не содержит структурированных признаков; используйте --run-id)")
        return
    print(f"\nКритерий готовности (цель reach_1r, train {ready['train'][0]}..{ready['train'][1]}, test {ready['test'][0]}..{ready['test'][1]}, "
          f"порог AUC {AUC_THRESHOLD}):")
    if "error" in ready:
        print("  ", ready["error"])
        return
    if ready["reach_1r_proxy"]:
        print("  ВНИМАНИЕ: в прогоне нет explicit reach_1r (до миграции 008) - использован прокси mfe_r >= 1")
    for name in ("logistic", "gboost"):
        r = ready[name]
        print(f"  {name:9s} AUC {r['auc']:.3f}   net_r верхние 20 %: {_num(r['net_r_top20'])}   нижние 20 %: {_num(r['net_r_bottom20'])}   "
              f"(среднее по тесту {_num(r['net_r_test_mean'])})   {'ПРОШЁЛ' if r['passes'] else 'не прошёл'}")
    counts = ", ".join(f"{m}: {n}" + ("" if n >= MIN_CARDS_PER_TEST_MONTH else " (<300!)") for m, n in ready["test_month_counts"].items())
    print(f"  карточек по месяцам теста: {counts}; групп убрано из теста: {ready['groups_dropped_from_test']}; "
          f"train убрано эмбарго (горизонт {ready['horizon_hours']} ч): {ready['train_dropped_by_embargo']}; net_r для критерия: {ready['net_col']}")
    print(f"  ИТОГ: данные {'ГОТОВЫ' if ready['ready'] else 'НЕ готовы'} к обучению")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id")
    ap.add_argument("--jsonl")
    ap.add_argument("--include-holdout", action="store_true", help="also show 2026-09 and 2026-10 (never use them for tuning)")
    ap.add_argument("--journal-id", default=None, help="id for the journal row (default: experiment id of the run)")
    ap.add_argument("--control", default=None, help="run id of the paired control (same config + direction_override random): per-month experiment - control")
    ap.add_argument("--train", default="..".join(TRAIN_MONTHS), help="train months, inclusive, YYYY-MM..YYYY-MM (default %(default)s)")
    ap.add_argument("--test", default="..".join(TEST_MONTHS), help="test months, inclusive, YYYY-MM..YYYY-MM (default %(default)s)")
    ap.add_argument("--hypothesis", default="—")
    ap.add_argument("--changes", default=None, help="text for the 'Изменения' column (default: fields that differ from E00)")
    args = ap.parse_args(argv)
    if not args.run_id and not args.jsonl:
        ap.error("give --run-id and/or --jsonl")

    meta = {}
    if args.run_id:
        meta_path = run_dir(args.run_id) / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        df = load_run(args.run_id)
    else:
        df = load_jsonl(args.jsonl)
    if args.include_holdout:
        print("!!! ВНИМАНИЕ: --include-holdout показывает отложенные месяцы 2026-09 и 2026-10. Не использовать для настройки.", file=sys.stderr)
    shown = drop_holdout(df, args.include_holdout)
    table = monthly_table(shown)
    eco = economics(table, shown)
    sc = (meta.get("settings") or {}).get("scanner") or {}
    horizon = float(sc.get("horizon_hours") or (meta.get("settings") or {}).get("horizon_hours") or 4)
    ready = readiness(drop_holdout(df, False), horizon, tuple(args.train.split("..")), tuple(args.test.split(".."))) if args.run_id else None

    print_report(table, eco, ready, args.include_holdout)
    comparison = None
    if args.control:
        comparison = control_comparison(drop_holdout(df, False), drop_holdout(load_run(args.control), False))
        print_control(comparison, args.control)
    settings = meta.get("settings")
    journal_id = args.journal_id or (settings or {}).get("scanner", {}).get("experiment_id") or "E??"
    changes = args.changes or (changes_vs_default(settings) if settings else "—")
    row = journal_row(journal_id, datetime.now(timezone.utc).strftime("%Y-%m-%d"), args.hypothesis, changes, eco, ready)
    print("\nСтрока журнала (docs/research/experiments.md):\n" + row)

    if args.run_id:
        result = {"run_id": args.run_id, "code_version": meta.get("code_version"), "settings": settings, "holdout_included": args.include_holdout,
                  "monthly": table, "economics": eco, "readiness": ready, "control": args.control, "control_comparison": comparison, "journal_row": row}
        (run_dir(args.run_id) / "readiness.json").write_text(json.dumps(result, indent=1, ensure_ascii=False, default=float))
        print(f"\nJSON: {run_dir(args.run_id) / 'readiness.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
