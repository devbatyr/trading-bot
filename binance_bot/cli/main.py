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


# CLI entry point
cli = app

if __name__ == "__main__":
    app()