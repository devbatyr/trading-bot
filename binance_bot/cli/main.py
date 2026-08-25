"""CLI commands - simplified version."""

import typer
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box
from typing import Optional
from datetime import datetime

from binance_bot.core.config import get_config
from binance_bot.core.database import init_db, get_db, SignalStatus, TradeStatus
from binance_bot.core.exchange_client import BinanceFuturesClient
from binance_bot.analyzer.signal_generator import SignalGenerator
from binance_bot.analyzer.signal_tracker import SignalTracker
from binance_bot.trading.order_manager import OrderManager

app = typer.Typer(help="Binance Futures Trading Bot")
console = Console()


def get_exchange():
    """Get exchange client."""
    return BinanceFuturesClient()


def get_signal_generator():
    """Get signal generator."""
    return SignalGenerator(get_exchange())


def get_order_manager():
    """Get order manager."""
    return OrderManager(get_exchange())


@app.command()
def init():
    """Initialize database."""
    console.print("[bold green]Initializing...[/bold green]")
    init_db()
    console.print("[green]✓ Database ready[/green]")


@app.command()
def scan():
    """Scan market for signals."""
    console.print("[bold]Scanning market...[/bold]")

    try:
        generator = get_signal_generator()
        signals = generator.scan_market()

        if not signals:
            console.print("[dim]No high-confidence signals found[/dim]")
            return

        table = Table(title=f"Signals ({len(signals)} found)", box=box.ROUNDED)
        table.add_column("Symbol", style="cyan")
        table.add_column("Dir", style="bold")
        table.add_column("Conf", justify="right")
        table.add_column("Entry", justify="right")
        table.add_column("SL", justify="right")
        table.add_column("TP", justify="right")

        for sig in signals:
            color = "green" if sig.direction == "long" else "red"
            table.add_row(
                sig.symbol,
                f"[{color}]{sig.direction.upper()}[/{color}]",
                f"{sig.confidence:.1f}%",
                f"${sig.entry_price:,.2f}",
                f"${sig.stop_loss:,.2f}",
                f"${sig.take_profit:,.2f}",
            )

        console.print(table)

        # Save to database
        saved = 0
        for sig in signals:
            try:
                db_signal = generator.create_database_signal(sig)
                if db_signal:
                    saved += 1
            except Exception as e:
                logger = __import__('structlog').get_logger()
                logger.error("Failed to save signal", error=str(e))

        console.print(f"\n[green]✓ {saved} signals saved to database[/green]")
        console.print("Use: [bold]python -m binance_bot signals[/bold] to view pending")
        console.print("Use: [bold]python -m binance_bot approve [ID][/bold] to execute")

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def signals():
    """Show pending signals."""
    from binance_bot.core.database import TradeSignal

    with get_db() as db:
        pending = db.query(TradeSignal).filter(
            TradeSignal.status == SignalStatus.PENDING
        ).order_by(TradeSignal.created_at.desc()).all()

    if not pending:
        console.print("[dim]No pending signals. Run 'scan' first.[/dim]")
        return

    table = Table(title="Pending Signals", box=box.ROUNDED)
    table.add_column("ID", style="dim")
    table.add_column("Symbol", style="cyan")
    table.add_column("Dir", style="bold")
    table.add_column("Conf", justify="right")
    table.add_column("Entry", justify="right")
    table.add_column("TP/SL", justify="right")

    for sig in pending:
        color = "green" if sig.direction == "long" else "red"
        table.add_row(
            str(sig.id),
            sig.symbol,
            f"[{color}]{sig.direction.upper()}[/{color}]",
            f"{sig.confidence_score:.1f}%",
            f"${sig.entry_price:,.2f}",
            f"R:{sig.risk_reward_ratio:.1f}",
        )

    console.print(table)


@app.command()
def approve(signal_id: int):
    """Approve and execute a signal."""
    from binance_bot.core.database import TradeSignal
    from binance_bot.trading.order_manager import approve_signal_and_trade

    with get_db() as db:
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()

        if not signal:
            console.print(f"[red]Signal {signal_id} not found[/red]")
            return

        if signal.status != SignalStatus.PENDING:
            console.print(f"[red]Signal not pending (status: {signal.status})[/red]")
            return

    # Show details
    console.print(Panel(
        f"[bold]{signal.symbol}[/bold] | {signal.direction.upper()}\n"
        f"Entry: ${signal.entry_price:,.2f}\n"
        f"SL: ${signal.stop_loss:,.2f} ({((signal.stop_loss/signal.entry_price)-1)*100:.1f}%)\n"
        f"TP: ${signal.take_profit:,.2f} ({((signal.take_profit/signal.entry_price)-1)*100:.1f}%)\n"
        f"Confidence: {signal.confidence_score:.1f}%",
        title=f"Signal #{signal_id}"
    ))

    if not typer.confirm("Execute this trade?"):
        console.print("Cancelled")
        return

    # Execute
    order_mgr = get_order_manager()
    result = approve_signal_and_trade(signal_id, order_mgr)

    if result.get("success"):
        trade = result.get("trade")
        console.print(f"[green]✓ Trade executed #{trade.id}[/green]")
        console.print(f"  Symbol: {trade.symbol}")
        console.print(f"  Entry: ${trade.entry_price:,.2f}")
        console.print(f"  Size: {trade.entry_quantity:.6f}")
    else:
        console.print(f"[red]✗ Failed: {result.get('error', 'Unknown')}[/red]")


@app.command()
def reject(signal_id: int):
    """Reject a signal."""
    from binance_bot.core.database import TradeSignal

    with get_db() as db:
        signal = db.query(TradeSignal).filter(TradeSignal.id == signal_id).first()

        if not signal:
            console.print(f"[red]Signal {signal_id} not found[/red]")
            return

        signal.status = SignalStatus.REJECTED
        db.commit()

    console.print(f"[green]✓ Signal {signal_id} rejected[/green]")


@app.command()
def positions():
    """Show open positions."""
    from binance_bot.core.database import ExecutedTrade

    with get_db() as db:
        positions = db.query(ExecutedTrade).filter(
            ExecutedTrade.status == TradeStatus.OPEN
        ).all()

    if not positions:
        console.print("[dim]No open positions[/dim]")
        return

    exchange = get_exchange()

    table = Table(title="Open Positions", box=box.ROUNDED)
    table.add_column("ID", style="dim")
    table.add_column("Symbol", style="cyan")
    table.add_column("Dir", style="bold")
    table.add_column("Entry", justify="right")
    table.add_column("Current", justify="right")
    table.add_column("P&L", justify="right")
    table.add_column("SL / TP", justify="right")

    for pos in positions:
        try:
            current = exchange.get_ticker_price(pos.symbol)
            if pos.direction == "long":
                pnl_pct = ((current - pos.entry_price) / pos.entry_price) * 100 * pos.leverage
            else:
                pnl_pct = ((pos.entry_price - current) / pos.entry_price) * 100 * pos.leverage
        except:
            current = pos.entry_price
            pnl_pct = 0

        color = "green" if pos.direction == "long" else "red"
        pnl_color = "green" if pnl_pct >= 0 else "red"

        table.add_row(
            str(pos.id),
            pos.symbol,
            f"[{color}]{pos.direction.upper()}[/{color}]",
            f"${pos.entry_price:,.2f}",
            f"${current:,.2f}",
            f"[{pnl_color}]{pnl_pct:+.2f}%[/{pnl_color}]",
            f"${pos.stop_loss_price:,.0f}/${pos.take_profit_price:,.0f}",
        )

    console.print(table)


@app.command()
def close(symbol: str):
    """Close position by symbol."""
    from binance_bot.trading.order_manager import close_position_by_id
    from binance_bot.core.database import ExecutedTrade

    with get_db() as db:
        trade = db.query(ExecutedTrade).filter(
            ExecutedTrade.symbol == symbol.upper(),
            ExecutedTrade.status == TradeStatus.OPEN
        ).first()

        if not trade:
            console.print(f"[red]No open position for {symbol}[/red]")
            return

    if not typer.confirm(f"Close {symbol} position?"):
        return

    order_mgr = get_order_manager()
    result = close_position_by_id(trade.id, order_mgr)

    if result.get("success"):
        pnl = result.get("pnl", 0)
        color = "green" if pnl >= 0 else "red"
        console.print(f"[green]✓ Position closed[/green]")
        console.print(f"  Exit: ${result.get('exit_price', 0):,.2f}")
        console.print(f"  P&L: [{color}]{pnl:+.2f} USDT[/{color}]")
    else:
        console.print(f"[red]✗ Failed: {result.get('error')}[/red]")


@app.command()
def history(limit: int = 20):
    """Show trade history."""
    from binance_bot.core.database import ExecutedTrade

    with get_db() as db:
        trades = db.query(ExecutedTrade).filter(
            ExecutedTrade.status == TradeStatus.CLOSED
        ).order_by(ExecutedTrade.closed_at.desc()).limit(limit).all()

    if not trades:
        console.print("[dim]No closed trades[/dim]")
        return

    table = Table(title="Trade History", box=box.ROUNDED)
    table.add_column("Symbol", style="cyan")
    table.add_column("Dir", style="bold")
    table.add_column("Entry", justify="right")
    table.add_column("Exit", justify="right")
    table.add_column("P&L", justify="right")

    total_pnl = 0
    wins = 0

    for t in trades:
        pnl = t.realized_pnl or 0
        total_pnl += pnl
        if pnl > 0:
            wins += 1

        color = "green" if t.direction == "long" else "red"
        pnl_color = "green" if pnl >= 0 else "red"

        table.add_row(
            t.symbol,
            f"[{color}]{t.direction.upper():>4}[/{color}]",
            f"${t.entry_price:,.2f}",
            f"${t.exit_price:,.2f}" if t.exit_price else "-",
            f"[{pnl_color}]{pnl:+,.2f}[/{pnl_color}]",
        )

    console.print(table)

    win_rate = (wins / len(trades) * 100) if trades else 0
    pnl_color = "green" if total_pnl >= 0 else "red"
    console.print(f"\n[bold]Win Rate:[/bold] {win_rate:.1f}% ({wins}/{len(trades)})")
    console.print(f"[bold]Total P&L:[/bold] [{pnl_color}]{total_pnl:+.2f} USDT[/{pnl_color}]")


@app.command()
def status():
    """Show account status."""
    try:
        exchange = get_exchange()
        balance = exchange.get_account_balance("USDT")

        console.print(Panel(
            f"Balance: ${balance['wallet_balance']:,.2f} USDT\n"
            f"Available: ${balance['available_balance']:,.2f} USDT\n"
            f"Unrealized P&L: ${balance['unrealized_pnl']:,.2f} USDT",
            title="Account"
        ))

        from binance_bot.core.database import ExecutedTrade
        with get_db() as db:
            open_count = db.query(ExecutedTrade).filter(
                ExecutedTrade.status == TradeStatus.OPEN
            ).count()

        console.print(f"Open positions: {open_count}")

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def config():
    """Show configuration."""
    cfg = get_config()

    console.print(Panel(
        f"Mode: {cfg.trading_mode}\n"
        f"DRY_RUN: {cfg.dry_run}\n"
        f"Risk per trade: {cfg.risk_per_trade*100:.0f}%\n"
        f"Leverage: {cfg.leverage}x\n"
        f"Max positions: {cfg.max_positions}"
    ))


@app.command()
def resolve():
    """Resolve expired signals and record their outcomes."""
    console.print("[bold]Resolving expired signals...[/bold]")

    try:
        tracker = SignalTracker(get_exchange())
        results = tracker.resolve_expired_signals()

        if not results:
            console.print("[dim]No expired signals to resolve[/dim]")
            return

        table = Table(title=f"Resolved Signals ({len(results)})", box=box.ROUNDED)
        table.add_column("ID", style="dim")
        table.add_column("Symbol", style="cyan")
        table.add_column("Dir", style="bold")
        table.add_column("Outcome", justify="center")
        table.add_column("Max Profit", justify="right")
        table.add_column("Max Loss", justify="right")

        tp_count = 0
        sl_count = 0
        neutral_count = 0

        for r in results:
            if r["outcome"] == "tp_hit":
                outcome_str = "[green]TP HIT[/green]"
                tp_count += 1
            elif r["outcome"] == "sl_hit":
                outcome_str = "[red]SL HIT[/red]"
                sl_count += 1
            else:
                outcome_str = "[yellow]NEUTRAL[/yellow]"
                neutral_count += 1

            dir_color = "green" if r["direction"] == "long" else "red"
            table.add_row(
                str(r["signal_id"]),
                r["symbol"],
                f"[{dir_color}]{r['direction'].upper()}[/{dir_color}]",
                outcome_str,
                f"{r['max_profit_pct']:+.2f}%",
                f"{r['max_loss_pct']:+.2f}%",
            )

        console.print(table)
        console.print(
            f"\n[green]TP: {tp_count}[/green] | [red]SL: {sl_count}[/red] | [yellow]Neutral: {neutral_count}[/yellow]"
        )

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def missed():
    """Show missed signals statistics."""
    console.print("[bold]Missed Signals Analysis[/bold]")

    try:
        tracker = SignalTracker(get_exchange())
        stats = tracker.get_signal_accuracy_stats()
        missed = tracker.get_missed_signals_report()

        if stats["total"] == 0:
            console.print("[dim]No resolved signals yet. Run 'resolve' first.[/dim]")
            return

        # Overall accuracy
        console.print(Panel(
            f"Total Signals: {stats['total']}\n"
            f"[green]TP Hit: {stats['tp_hit_pct']:.1f}%[/green]\n"
            f"[red]SL Hit: {stats['sl_hit_pct']:.1f}%[/red]\n"
            f"[yellow]Neutral: {stats['neutral_pct']:.1f}%[/yellow]",
            title="Signal Accuracy"
        ))

        if missed:
            table = Table(title=f"Missed Profitable Signals ({len(missed)})", box=box.ROUNDED)
            table.add_column("ID", style="dim")
            table.add_column("Symbol", style="cyan")
            table.add_column("Dir", style="bold")
            table.add_column("Conf", justify="right")
            table.add_column("Entry", justify="right")
            table.add_column("TP", justify="right")
            table.add_column("Max Profit", justify="right")

            total_missed_profit = 0.0
            for m in missed:
                color = "green" if m["direction"] == "long" else "red"
                table.add_row(
                    str(m["signal_id"]),
                    m["symbol"],
                    f"[{color}]{m['direction'].upper()}[/{color}]",
                    f"{m['confidence']:.1f}%",
                    f"${m['entry']:,.2f}" if m["entry"] else "-",
                    f"${m['tp']:,.2f}" if m["tp"] else "-",
                    f"[green]+{m['max_profit_pct']:.2f}%[/green]",
                )
                total_missed_profit += m["max_profit_pct"] or 0

            console.print(table)
            console.print(
                f"\n[bold]Total missed profit:[/bold] [green]+{total_missed_profit:.2f}%[/green] "
                f"(~{total_missed_profit * 0.02:.2f}x risk)"
            )
        else:
            console.print("[dim]No missed profitable signals[/dim]")

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def stats():
    """Show comprehensive trading statistics."""
    console.print("[bold]Trading Statistics[/bold]")

    try:
        from binance_bot.core.database import ExecutedTrade, SignalOutcome, TradeSignal

        with get_db() as db:
            # Section 1: Executed trades
            executed = db.query(ExecutedTrade).filter(ExecutedTrade.status == TradeStatus.CLOSED).all()
            if executed:
                total_pnl = sum(t.realized_pnl or 0 for t in executed)
                wins = sum(1 for t in executed if (t.realized_pnl or 0) > 0)
                win_rate = (wins / len(executed)) * 100
                pnl_color = "green" if total_pnl >= 0 else "red"

                console.print(Panel(
                    f"Closed Trades: {len(executed)}\n"
                    f"Win Rate: {win_rate:.1f}% ({wins}/{len(executed)})\n"
                    f"Total P&L: [{pnl_color}]{total_pnl:+.2f} USDT[/{pnl_color}]",
                    title="Executed Trades"
                ))
            else:
                console.print(Panel("No closed trades yet", title="Executed Trades"))

            # Section 2: Signal accuracy
            tracker = SignalTracker(get_exchange())
            acc = tracker.get_signal_accuracy_stats()
            if acc["total"] > 0:
                console.print(Panel(
                    f"Total Resolved Signals: {acc['total']}\n"
                    f"[green]TP Hit: {acc['tp_hit_pct']:.1f}%[/green]\n"
                    f"[red]SL Hit: {acc['sl_hit_pct']:.1f}%[/red]\n"
                    f"[yellow]Neutral: {acc['neutral_pct']:.1f}%[/yellow]\n"
                    f"Avg Max Profit: +{acc['avg_max_profit']:.2f}%\n"
                    f"Avg Max Loss: {acc['avg_max_loss']:.2f}%",
                    title="Signal Accuracy"
                ))

                # Section 3: Missed vs Executed
                console.print(Panel(
                    f"Missed TP hits: {acc['missed_tp']}\n"
                    f"Missed SL hits: {acc['missed_sl']}\n"
                    f"Missed profit: [green]+{acc['missed_profit_pct']:.2f}%[/green]",
                    title="Opportunity Cost"
                ))
            else:
                console.print(Panel("No resolved signals yet. Run 'resolve'.", title="Signal Accuracy"))

            # Section 4: Higher TF impact
            aligned_signals = db.query(TradeSignal).filter(
                TradeSignal.higher_tf_trend.in_(["bullish", "bearish"]),
                TradeSignal.outcome_recorded == True,
            ).all()

            if aligned_signals:
                aligned_with_outcome = (
                    db.query(TradeSignal, SignalOutcome)
                    .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                    .filter(
                        TradeSignal.higher_tf_trend.in_(["bullish", "bearish"]),
                    )
                    .all()
                )

                aligned_tp = sum(1 for _, o in aligned_with_outcome if o.outcome == "tp_hit")
                aligned_total = len(aligned_with_outcome)
                if aligned_total > 0:
                    aligned_wr = (aligned_tp / aligned_total) * 100
                    console.print(Panel(
                        f"Higher TF aligned signals: {aligned_total}\n"
                        f"TP hit rate: {aligned_wr:.1f}%",
                        title="Higher TF Impact"
                    ))

            # Section 5: Funding impact
            extreme_funding = db.query(TradeSignal).filter(
                TradeSignal.funding_rate != None,
                TradeSignal.outcome_recorded == True,
            ).all()

            if extreme_funding:
                with_funding = (
                    db.query(TradeSignal, SignalOutcome)
                    .join(SignalOutcome, TradeSignal.id == SignalOutcome.signal_id)
                    .filter(TradeSignal.funding_rate != None)
                    .all()
                )

                extreme = [o for s, o in with_funding if abs(s.funding_rate or 0) > 0.0005]
                if extreme:
                    extreme_tp = sum(1 for o in extreme if o.outcome == "tp_hit")
                    extreme_wr = (extreme_tp / len(extreme)) * 100
                    console.print(Panel(
                        f"Signals with extreme funding: {len(extreme)}\n"
                        f"TP hit rate: {extreme_wr:.1f}%",
                        title="Funding Impact"
                    ))

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def backtest(
    symbol: str,
    days: int = 30,
    timeframe: str = "15m",
):
    """Run backtest on historical data."""
    from binance_bot.analyzer.backtester import Backtester

    console.print(f"[bold]Running backtest for {symbol}[/bold]")
    console.print(f"Period: {days} days | Timeframe: {timeframe}")

    try:
        backtester = Backtester(get_exchange())
        summary = backtester.run(symbol, days, timeframe)

        if summary.total_signals == 0:
            console.print("[yellow]No signals generated during backtest period[/yellow]")
            return

        # Summary panel
        console.print(Panel(
            f"Total Signals: {summary.total_signals}\n"
            f"[green]TP Hits: {summary.tp_hits} ({summary.tp_hits/summary.total_signals*100:.1f}%)[/green]\n"
            f"[red]SL Hits: {summary.sl_hits} ({summary.sl_hits/summary.total_signals*100:.1f}%)[/red]\n"
            f"[yellow]Neutral: {summary.neutrals} ({summary.neutrals/summary.total_signals*100:.1f}%)[/yellow]\n"
            f"Win Rate: {summary.win_rate:.1f}%\n"
            f"Profit Factor: {summary.profit_factor:.2f}\n"
            f"Avg Profit: +{summary.avg_profit:.2f}%\n"
            f"Avg Loss: {summary.avg_loss:.2f}%",
            title=f"Backtest Results: {symbol}"
        ))

        # Show recent trades
        if summary.results:
            table = Table(title="Recent Backtest Trades", box=box.ROUNDED)
            table.add_column("Time", style="dim")
            table.add_column("Dir", style="bold")
            table.add_column("Entry", justify="right")
            table.add_column("Outcome", justify="center")
            table.add_column("P&L", justify="right")

            for r in summary.results[-10:]:  # Show last 10
                dir_color = "green" if r.direction == "long" else "red"
                if r.outcome == "tp_hit":
                    outcome_str = "[green]TP[/green]"
                    pnl_color = "green"
                elif r.outcome == "sl_hit":
                    outcome_str = "[red]SL[/red]"
                    pnl_color = "red"
                else:
                    outcome_str = "[yellow]N/A[/yellow]"
                    pnl_color = "white"

                table.add_row(
                    r.entry_time.strftime("%m-%d %H:%M"),
                    f"[{dir_color}]{r.direction.upper()}[/{dir_color}]",
                    f"${r.entry_price:,.2f}",
                    outcome_str,
                    f"[{pnl_color}]{r.pnl_percent:+.2f}%[/{pnl_color}]",
                )

            console.print(table)

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


@app.command()
def websocket(
    action: str = "start",
    symbols: Optional[str] = None,
):
    """Start/stop WebSocket client for real-time data.

    ACTION: start, stop, status
    SYMBOLS: comma-separated list (e.g., BTCUSDT,ETHUSDT)
    """
    from binance_bot.websocket_client import get_websocket_client

    ws = get_websocket_client()

    if action == "start":
        console.print("[bold]Starting WebSocket client...[/bold]")
        ws.connect()

        if symbols:
            symbol_list = [s.strip().upper() for s in symbols.split(",")]
            for symbol in symbol_list:
                ws.subscribe_ticker(symbol)
                console.print(f"  Subscribed: {symbol}")

        console.print("[green]✓ WebSocket running. Press Ctrl+C to stop.[/green]")

        try:
            import time
            while True:
                time.sleep(1)
                # Show price updates
                if ws.subscribed_symbols:
                    table = Table(title="Live Prices", box=box.ROUNDED)
                    table.add_column("Symbol", style="cyan")
                    table.add_column("Price", justify="right")
                    table.add_column("Updated", justify="right")

                    for symbol in sorted(ws.subscribed_symbols):
                        price = ws.get_price(symbol)
                        if price:
                            from time import time
                            age = time() - ws.last_update.get(symbol, 0)
                            table.add_row(
                                symbol,
                                f"${price:,.2f}",
                                f"{age:.1f}s ago"
                            )
                        else:
                            table.add_row(symbol, "-", "waiting...")

                    console.clear()
                    console.print(table)
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopping...[/yellow]")
            ws.disconnect()

    elif action == "stop":
        ws.disconnect()
        console.print("[green]✓ WebSocket stopped[/green]")

    elif action == "status":
        if ws.is_connected():
            console.print(f"[green]Status: Connected[/green]")
            console.print(f"Subscribed symbols: {', '.join(ws.subscribed_symbols)}")
        else:
            console.print("[red]Status: Disconnected[/red]")

    else:
        console.print("[red]Unknown action. Use: start, stop, status[/red]")


@app.command()
def daemon():
    """Run the trading daemon: scheduler + Telegram bot (Ctrl+C to stop)."""
    from binance_bot.daemon import run_daemon
    run_daemon()


# CLI entry point
cli = app

if __name__ == "__main__":
    app()