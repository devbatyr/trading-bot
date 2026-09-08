"""Trading session management: ACTIVE vs QUIET mode with timezone support."""

from datetime import datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.models import SystemState

logger = get_logger(__name__)


class TradingSessionManager:
    """Manages trading session mode (active/quiet) with timezone awareness."""

    def __init__(self):
        self.config = get_config()
        self.tz = ZoneInfo(self.config.trading_timezone)
        self._previous_mode: Optional[str] = None

    def get_current_mode(self) -> str:
        """Determine current mode: active or quiet."""
        # Check manual override first
        override = self._get_manual_override()
        if override:
            return override

        # Auto time-based mode
        now = datetime.now(self.tz)
        start = self._parse_time(self.config.trading_session_start)
        end = self._parse_time(self.config.trading_session_end)

        if start <= now.time() <= end:
            return "active"
        return "quiet"

    def _get_manual_override(self) -> Optional[str]:
        """Check if manual override is active."""
        try:
            with get_db() as db:
                state = (
                    db.query(SystemState)
                    .filter(SystemState.key == "trading_mode")
                    .first()
                )
                if not state or not state.value:
                    return None

                override_until = state.value.get("override_until")
                source = state.value.get("source", "auto")

                # If manual override with expiry
                if override_until and source in ("manual_api", "manual_telegram"):
                    until = datetime.fromisoformat(override_until)
                    if until > datetime.utcnow():
                        return state.value.get("mode", "active")
                    # Expired — clear override
                    self._clear_override(db)
                    return None

                # If manual override without expiry (indefinite)
                if source in ("manual_api", "manual_telegram"):
                    return state.value.get("mode", "active")

        except Exception as e:
            logger.error("Failed to check manual override", error=str(e))

        return None

    def _clear_override(self, db) -> None:
        """Clear expired manual override and revert to auto."""
        state = db.query(SystemState).filter(SystemState.key == "trading_mode").first()
        if state:
            state.value = {"mode": self.get_auto_mode(), "source": "auto", "override_until": None}
            db.commit()
            logger.info("Manual override expired, reverted to auto")

    def get_auto_mode(self) -> str:
        """Get mode based purely on time (no override)."""
        now = datetime.now(self.tz)
        start = self._parse_time(self.config.trading_session_start)
        end = self._parse_time(self.config.trading_session_end)
        if start <= now.time() <= end:
            return "active"
        return "quiet"

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        hour, minute = map(int, time_str.split(":"))
        return time(hour, minute)

    def calculate_expires_at(self, created_at: datetime) -> datetime:
        """Calculate signal expiry: min(created_at + 4h, end of trading day)."""
        tz_created = created_at.replace(tzinfo=None)
        four_hours = tz_created + timedelta(hours=4)

        # End of trading day at 18:00 in configured timezone
        end_of_day = tz_created.replace(
            hour=self._parse_time(self.config.trading_session_end).hour,
            minute=self._parse_time(self.config.trading_session_end).minute,
            second=0,
            microsecond=0,
        )

        # If created before trading end, cap at end of day
        if tz_created < end_of_day:
            return min(four_hours, end_of_day)

        # If created after trading hours (shouldn't happen in active mode)
        return four_hours

    def set_manual_override(self, mode: str, source: str, until: Optional[datetime] = None) -> None:
        """Set manual mode override."""
        try:
            with get_db() as db:
                state = (
                    db.query(SystemState)
                    .filter(SystemState.key == "trading_mode")
                    .first()
                )
                if not state:
                    state = SystemState(key="trading_mode", value={})
                    db.add(state)

                state.value = {
                    "mode": mode,
                    "source": source,
                    "override_until": until.isoformat() if until else None,
                }
                db.commit()
                logger.info("Manual override set", mode=mode, source=source, until=until)
        except Exception as e:
            logger.error("Failed to set manual override", error=str(e))
            raise

    def clear_manual_override(self) -> None:
        """Clear manual override and revert to auto."""
        try:
            with get_db() as db:
                state = (
                    db.query(SystemState)
                    .filter(SystemState.key == "trading_mode")
                    .first()
                )
                if state:
                    state.value = {
                        "mode": self.get_auto_mode(),
                        "source": "auto",
                        "override_until": None,
                    }
                    db.commit()
                    logger.info("Manual override cleared")
        except Exception as e:
            logger.error("Failed to clear manual override", error=str(e))
            raise

    def get_previous_mode(self) -> Optional[str]:
        return self._previous_mode

    def set_previous_mode(self, mode: str) -> None:
        self._previous_mode = mode

    def check_mode_transition(self) -> Optional[str]:
        """Check if mode changed since last check. Returns transition string or None."""
        current = self.get_current_mode()
        previous = self.get_previous_mode()

        if previous and previous != current:
            transition = f"{previous}->{current}"
            logger.info("Mode transition detected", transition=transition)
            return transition

        return None
