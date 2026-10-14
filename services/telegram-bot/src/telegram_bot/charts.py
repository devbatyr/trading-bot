"""Matplotlib chart generators for Telegram Bot (TASK-5.4, TASK-5.5)."""

import io
from datetime import datetime
from typing import Any

import matplotlib
matplotlib.use("Agg")  # Headless backend for container environment
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np

from shared.timeutil import to_naive_utc


def generate_analytics_chart(trades: list[dict[str, Any]], outcomes: list[dict[str, Any]]) -> bytes:
    """
    Generate rich 3-panel analytics dashboard image:
    1. Cumulative Equity Curve (30-day / all-time)
    2. Realized PnL / Outcome Return by Symbol
    3. Win / Loss Outcome Distribution
    """
    plt.close("all")
    fig = plt.figure(figsize=(12, 8), facecolor="#131722")

    # Dark theme styling
    plt.rcParams.update({
        "text.color": "#d1d4dc",
        "axes.labelcolor": "#d1d4dc",
        "xtick.color": "#787b86",
        "ytick.color": "#787b86",
        "axes.edgecolor": "#2a2e39",
        "grid.color": "#2a2e39",
        "grid.linestyle": "--",
        "grid.alpha": 0.5,
    })

    # Prepare timeline and equity curve data
    # Use outcomes if available, otherwise trades
    events = []
    for o in outcomes:
        pnl = o.get("pnl_pct", 0.0)
        dt = to_naive_utc(o.get("resolved_at")) or datetime.utcnow()
        sym = o.get("symbol", "UNKNOWN")
        outcome = o.get("outcome", "neutral")
        events.append({"dt": dt, "pnl": pnl, "symbol": sym, "outcome": outcome})

    for t in trades:
        pnl = t.get("realized_pnl_percent") or (t.get("realized_pnl", 0.0) * 10)
        dt = to_naive_utc(t.get("closed_at") or t.get("opened_at")) or datetime.utcnow()
        sym = t.get("symbol", "UNKNOWN")
        outcome = "tp_hit" if pnl > 0 else ("sl_hit" if pnl < 0 else "neutral")
        events.append({"dt": dt, "pnl": pnl, "symbol": sym, "outcome": outcome})

    # If no real data, produce a simulated trajectory starting at initial capital
    if not events:
        events = [
            {"dt": datetime.utcnow(), "pnl": 0.0, "symbol": "BTCUSDT", "outcome": "tp_hit"}
        ]

    events.sort(key=lambda x: x["dt"])

    # 1. Top Panel: Cumulative Equity Curve (Span across both columns)
    ax1 = plt.subplot2grid((2, 2), (0, 0), colspan=2)
    ax1.set_facecolor("#1e222d")
    ax1.set_title("30-Day Cumulative Equity Curve & Growth (%)", fontsize=14, fontweight="bold", pad=12, color="#f0b90b")

    cum_pnl = [0.0]
    dates = [events[0]["dt"]]
    running = 0.0
    for e in events:
        running += e["pnl"]
        cum_pnl.append(running)
        dates.append(e["dt"])

    ax1.plot(dates, cum_pnl, color="#26a69a" if cum_pnl[-1] >= 0 else "#ef5350", linewidth=2.5, label="Cumulative PnL %")
    ax1.fill_between(
        dates,
        cum_pnl,
        0,
        color="#26a69a" if cum_pnl[-1] >= 0 else "#ef5350",
        alpha=0.18,
    )
    ax1.axhline(0, color="#787b86", linestyle=":", linewidth=1)
    ax1.grid(True)
    ax1.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"{y:+.1f}%"))
    ax1.legend(loc="upper left", framealpha=0.3, facecolor="#1e222d", edgecolor="#2a2e39")

    # 2. Bottom-Left Panel: PnL by Symbol
    ax2 = plt.subplot2grid((2, 2), (1, 0))
    ax2.set_facecolor("#1e222d")
    ax2.set_title("Performance by Symbol (%)", fontsize=12, fontweight="bold", pad=10, color="#f0b90b")

    symbol_pnl = {}
    for e in events:
        sym = e["symbol"].replace("USDT", "")
        symbol_pnl[sym] = symbol_pnl.get(sym, 0.0) + e["pnl"]

    # Sort symbols by abs pnl, take top 8
    sorted_syms = sorted(symbol_pnl.items(), key=lambda x: abs(x[1]), reverse=True)[:8]
    if sorted_syms:
        sym_names = [s[0] for s in sorted_syms]
        sym_vals = [s[1] for s in sorted_syms]
        colors = ["#26a69a" if v >= 0 else "#ef5350" for v in sym_vals]

        y_pos = np.arange(len(sym_names))
        ax2.barh(y_pos, sym_vals, color=colors, height=0.6, edgecolor="#2a2e39")
        ax2.set_yticks(y_pos)
        ax2.set_yticklabels(sym_names, fontsize=10, fontweight="bold")
        ax2.invert_yaxis()
        ax2.xaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:+.1f}%"))
    else:
        ax2.text(0.5, 0.5, "No Trades Yet", ha="center", va="center", color="#787b86")
    ax2.grid(True)

    # 3. Bottom-Right Panel: Outcomes & Winrate Donut
    ax3 = plt.subplot2grid((2, 2), (1, 1))
    ax3.set_facecolor("#1e222d")
    ax3.set_title("Outcome Distribution & Win Rate", fontsize=12, fontweight="bold", pad=10, color="#f0b90b")

    tp_count = sum(1 for e in events if "tp" in str(e["outcome"]).lower() or e["pnl"] > 0)
    sl_count = sum(1 for e in events if "sl" in str(e["outcome"]).lower() or e["pnl"] < 0)
    neutral_count = max(0, len(events) - tp_count - sl_count)

    total_valid = tp_count + sl_count
    win_rate = (tp_count / total_valid * 100) if total_valid > 0 else 0.0

    counts = [tp_count, sl_count]
    labels = ["Take Profit", "Stop Loss"]
    colors = ["#26a69a", "#ef5350"]
    if neutral_count > 0:
        counts.append(neutral_count)
        labels.append("Neutral/BE")
        colors.append("#787b86")

    # Filter zero counts
    pie_data = [(c, l, col) for c, l, col in zip(counts, labels, colors) if c > 0]
    if pie_data:
        p_counts, p_labels, p_cols = zip(*pie_data)
        wedges, texts, autotexts = ax3.pie(
            p_counts,
            labels=p_labels,
            colors=p_cols,
            autopct="%1.0f%%",
            pctdistance=0.75,
            startangle=140,
            wedgeprops=dict(width=0.45, edgecolor="#131722", linewidth=2),
        )
        for t in texts:
            t.set_color("#d1d4dc")
            t.set_fontsize(10)
        for at in autotexts:
            at.set_color("#ffffff")
            at.set_fontweight("bold")

        ax3.text(
            0,
            0,
            f"Win Rate\n{win_rate:.1f}%",
            ha="center",
            va="center",
            fontsize=12,
            fontweight="bold",
            color="#26a69a" if win_rate >= 50 else "#ef5350",
        )
    else:
        ax3.text(0.5, 0.5, "No Data", ha="center", va="center", color="#787b86")

    plt.tight_layout(pad=2.5)

    buf = io.BytesIO()
    plt.savefig(buf, format="png", bbox_inches="tight", dpi=140, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()


def generate_market_heatmap(tickers: list[dict[str, Any]]) -> bytes:
    """
    Generate 5x6 grid Market Heatmap image for top-30 coins:
    Green for positive 24h change, Red for negative 24h change.
    """
    plt.close("all")
    fig, ax = plt.subplots(figsize=(11, 7), facecolor="#131722")
    ax.set_facecolor("#131722")

    # Dark theme title
    fig.suptitle(
        f"Crypto Market 24h Heatmap — Top {min(30, len(tickers))} Movers",
        fontsize=15,
        fontweight="bold",
        color="#f0b90b",
        y=0.96,
    )

    # Need 30 items max
    top_tickers = tickers[:30]
    if not top_tickers:
        ax.text(0.5, 0.5, "No market data available", ha="center", va="center", color="#d1d4dc", fontsize=14)
        buf = io.BytesIO()
        plt.savefig(buf, format="png", bbox_inches="tight", dpi=140, facecolor=fig.get_facecolor())
        buf.seek(0)
        plt.close(fig)
        return buf.getvalue()

    cols = 6
    rows = 5

    # Draw boxes
    for idx, t in enumerate(top_tickers):
        if idx >= rows * cols:
            break
        r = idx // cols
        c = idx % cols

        sym = t.get("symbol", "").replace("USDT", "")
        change = float(t.get("priceChangePercent", t.get("price_change_pct", 0.0)))
        price = float(t.get("lastPrice", t.get("price", 0.0)))

        # Color mapping:
        # positive: green shade (#089981 -> #26a69a)
        # negative: red shade (#f23645 -> #ef5350)
        if change > 0:
            intensity = min(1.0, 0.35 + (change / 12.0) * 0.65)
            color = (0.05, 0.62 * intensity, 0.53 * intensity)
        elif change < 0:
            intensity = min(1.0, 0.35 + (abs(change) / 12.0) * 0.65)
            color = (0.94 * intensity, 0.21 * intensity, 0.27 * intensity)
        else:
            color = (0.16, 0.18, 0.22)

        # Plot rectangle (x, y, w, h)
        x = c
        y = rows - 1 - r  # top down
        rect = plt.Rectangle((x + 0.05, y + 0.05), 0.90, 0.90, facecolor=color, edgecolor="#2a2e39", linewidth=1.5, zorder=2)
        ax.add_patch(rect)

        # Text: Symbol, Price, Change %
        price_str = f"${price:,.2f}" if price >= 1.0 else f"${price:.4f}"
        change_str = f"{change:+.2f}%"

        ax.text(x + 0.5, y + 0.65, sym, ha="center", va="center", fontsize=11, fontweight="bold", color="#ffffff", zorder=3)
        ax.text(x + 0.5, y + 0.42, price_str, ha="center", va="center", fontsize=9, color="#d1d4dc", zorder=3)
        ax.text(x + 0.5, y + 0.22, change_str, ha="center", va="center", fontsize=10, fontweight="bold", color="#ffffff", zorder=3)

    ax.set_xlim(0, cols)
    ax.set_ylim(0, rows)
    ax.axis("off")

    plt.tight_layout(pad=2.0)

    buf = io.BytesIO()
    plt.savefig(buf, format="png", bbox_inches="tight", dpi=140, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()


def generate_backtest_chart(equity_curve: list[dict[str, Any]], symbol: str) -> bytes:
    """Generate backtest equity curve plot."""
    plt.close("all")
    fig, ax = plt.subplots(figsize=(10, 5), facecolor="#131722")
    ax.set_facecolor("#1e222d")

    plt.rcParams.update({
        "text.color": "#d1d4dc",
        "axes.labelcolor": "#d1d4dc",
        "xtick.color": "#787b86",
        "ytick.color": "#787b86",
        "axes.edgecolor": "#2a2e39",
        "grid.color": "#2a2e39",
        "grid.linestyle": "--",
        "grid.alpha": 0.5,
    })

    if not equity_curve:
        ax.text(0.5, 0.5, "No trades in backtest", ha="center", va="center", color="#d1d4dc")
    else:
        balances = [pt["balance"] for pt in equity_curve]
        times = [pt["time"] for pt in equity_curve]
        initial = balances[0] if balances else 1000.0

        pnl_pct = ((balances[-1] - initial) / initial) * 100 if initial > 0 else 0.0
        line_color = "#26a69a" if pnl_pct >= 0 else "#ef5350"

        ax.plot(times, balances, color=line_color, linewidth=2.2, label=f"Portfolio Balance ({pnl_pct:+.2f}%)")
        ax.fill_between(times, balances, initial, color=line_color, alpha=0.15)
        ax.axhline(initial, color="#787b86", linestyle=":", label="Initial Balance")

        ax.set_title(f"Backtest Simulation — {symbol} [Return: {pnl_pct:+.2f}%]", fontsize=13, fontweight="bold", color="#f0b90b", pad=12)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"${y:,.0f}"))
        ax.grid(True)
        ax.legend(loc="upper left", framealpha=0.3, facecolor="#1e222d", edgecolor="#2a2e39")

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format="png", bbox_inches="tight", dpi=140, facecolor=fig.get_facecolor())
    buf.seek(0)
    plt.close(fig)
    return buf.getvalue()
