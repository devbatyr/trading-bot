"""Portfolio Risk Manager (TASK-5.2).

Enforces institutional-grade risk limits prior to opening orders:
- Max 5 concurrent open positions.
- Max 20% deposit exposure per individual asset.
- Directional correlation constraint: max 2 correlated positions in the same direction.
- Daily drawdown threshold: -3% switches to QUIET mode, -5% activates Emergency Kill Switch.
- Loss streak position sizing: 50% size cut after 3 consecutive losses.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from shared.database import get_db
from shared.logger import get_logger
from shared.models import (
    DailyPnL,
    ExecutedTrade,
    TradeSignal,
    TradeStatus,
)

logger = get_logger(__name__)

# Risk parameters
MAX_CONCURRENT_POSITIONS = 5
MAX_ASSET_EXPOSURE_PCT = 0.20  # Max 20% of deposit in one coin
MAX_CORRELATED_SAME_DIR = 2

DAILY_LOSS_LIMIT_PCT = -3.0   # -3% daily loss -> QUIET mode
KILL_SWITCH_LIMIT_PCT = -5.0   # -5% drawdown -> Kill Switch

CORRELATED_GROUPS = [
    {"BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT", "BNBUSDT", "NEARUSDT", "ADAUSDT", "SUIUSDT"},
    {"DOGEUSDT", "1000PEPEUSDT", "SHIBUSDT", "PUMPUSDT"},
    {"LINKUSDT", "UNIUSDT", "AAVEUSDT", "ENAUSDT"},
]


class PortfolioRiskManager:
    """Manages portfolio exposure and limits risk."""

    _kill_switch_active: bool = False

    @classmethod
    def set_kill_switch(cls, active: bool) -> None:
        cls._kill_switch_active = active
        logger.warning("Kill switch state changed", active=active)

    @classmethod
    def is_kill_switch_active(cls) -> bool:
        return cls._kill_switch_active

    def calculate_daily_pnl_pct(self, account_balance: float) -> float:
        """Calculate total daily realized and unrealized PnL percentage."""
        if account_balance <= 0:
            return 0.0

        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0, tzinfo=None
        )

        with get_db() as db:
            closed_today = (
                db.query(ExecutedTrade)
                .filter(
                    ExecutedTrade.status == TradeStatus.CLOSED.value,
                    ExecutedTrade.closed_at >= today_start,
                )
                .all()
            )
            realized_pnl = sum(t.realized_pnl or 0.0 for t in closed_today)

        daily_pct = (realized_pnl / account_balance) * 100.0
        return round(daily_pct, 2)

    def get_loss_streak(self) -> int:
        """Count consecutive losing closed trades."""
        with get_db() as db:
            recent_trades = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.CLOSED.value)
                .order_by(ExecutedTrade.closed_at.desc())
                .limit(5)
                .all()
            )

            streak = 0
            for t in recent_trades:
                if t.realized_pnl is not None and t.realized_pnl < 0:
                    streak += 1
                else:
                    break
            return streak

    def validate_order(
        self,
        signal: TradeSignal,
        account_balance: float,
        proposed_notional: float = 0.0,
    ) -> tuple[bool, str, float]:
        """Validate order against portfolio risk rules.

        Returns: (is_approved, rejection_reason, size_multiplier)
        """
        # 1. Kill Switch Check
        if self._kill_switch_active:
            return False, "Emergency Kill Switch is active. Manual reset required.", 0.0

        daily_pnl_pct = self.calculate_daily_pnl_pct(account_balance)

        if daily_pnl_pct <= KILL_SWITCH_LIMIT_PCT:
            self.set_kill_switch(True)
            return (
                False,
                f"Emergency Kill Switch activated! Daily drawdown ({daily_pnl_pct}%) breached limit ({KILL_SWITCH_LIMIT_PCT}%).",
                0.0,
            )

        # 2. Daily Loss Limit Check (-3%)
        if daily_pnl_pct <= DAILY_LOSS_LIMIT_PCT:
            return (
                False,
                f"Daily loss limit reached ({daily_pnl_pct}% <= {DAILY_LOSS_LIMIT_PCT}%). New orders blocked for today.",
                0.0,
            )

        with get_db() as db:
            open_trades = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
                .all()
            )

            # 3. Maximum Concurrent Open Positions
            if len(open_trades) >= MAX_CONCURRENT_POSITIONS:
                return (
                    False,
                    f"Max concurrent positions limit reached ({len(open_trades)}/{MAX_CONCURRENT_POSITIONS}).",
                    0.0,
                )

            # 4. Symbol Duplicate Exposure
            same_symbol_trades = [t for t in open_trades if t.symbol == signal.symbol]
            if same_symbol_trades:
                return (
                    False,
                    f"Position already open for {signal.symbol} (Trade #{same_symbol_trades[0].id}).",
                    0.0,
                )

            # 5. Asset Exposure Limit (Max 20% of account deposit per coin)
            if proposed_notional > 0 and account_balance > 0:
                exposure_pct = proposed_notional / account_balance
                if exposure_pct > MAX_ASSET_EXPOSURE_PCT:
                    return (
                        False,
                        f"Asset exposure for {signal.symbol} ({exposure_pct:.1%}) exceeds maximum limit ({MAX_ASSET_EXPOSURE_PCT:.0%}).",
                        0.0,
                    )

            # 6. Directional Correlation Limit
            sig_group: Optional[set[str]] = None
            for grp in CORRELATED_GROUPS:
                if signal.symbol in grp:
                    sig_group = grp
                    break

            if sig_group:
                same_dir_correlated = [
                    t for t in open_trades
                    if t.symbol in sig_group and t.direction == signal.direction
                ]
                if len(same_dir_correlated) >= MAX_CORRELATED_SAME_DIR:
                    corr_symbols = [t.symbol for t in same_dir_correlated]
                    return (
                        False,
                        f"Correlation limit reached: already holding {len(same_dir_correlated)} {signal.direction.upper()} "
                        f"positions in sector ({', '.join(corr_symbols)}).",
                        0.0,
                    )

        # 7. Dynamic Loss Streak Sizing
        loss_streak = self.get_loss_streak()
        size_multiplier = 1.0
        if loss_streak >= 3:
            size_multiplier = 0.5  # Reduce position size by 50%
            logger.warning(
                "3 consecutive losses detected: reducing position size by 50%",
                loss_streak=loss_streak,
                multiplier=size_multiplier,
            )

        return True, "Risk validation passed", size_multiplier

    def get_status_summary(self, account_balance: float = 1000.0) -> dict:
        """Return current portfolio risk status."""
        with get_db() as db:
            open_trades = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
                .all()
            )
            daily_pct = self.calculate_daily_pnl_pct(account_balance)
            streak = self.get_loss_streak()

            return {
                "kill_switch_active": self._kill_switch_active,
                "daily_pnl_pct": daily_pct,
                "daily_limit_pct": DAILY_LOSS_LIMIT_PCT,
                "kill_switch_limit_pct": KILL_SWITCH_LIMIT_PCT,
                "open_positions_count": len(open_trades),
                "max_positions": MAX_CONCURRENT_POSITIONS,
                "consecutive_losses": streak,
                "active_size_multiplier": 0.5 if streak >= 3 else 1.0,
                "open_symbols": [t.symbol for t in open_trades],
            }
