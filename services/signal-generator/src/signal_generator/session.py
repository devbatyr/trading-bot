"""Trading session management: ACTIVE vs QUIET mode with timezone support."""

from datetime import datetime, time, timedelta, timezone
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
                    if until.tzinfo is None:
                        until = until.replace(tzinfo=timezone.utc)
                    else:
                        until = until.astimezone(timezone.utc)

                    now_utc = datetime.now(timezone.utc)
                    if until > now_utc:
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
        """Calculate signal expiry: min(created_at + 4h, end of trading day in local tz), returned in UTC."""
        if created_at.tzinfo is None:
            created_at_utc = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at_utc = created_at.astimezone(timezone.utc)

        # Convert to configured local timezone (e.g. Asia/Almaty)
        created_at_local = created_at_utc.astimezone(self.tz)
        session_end_time = self._parse_time(self.config.trading_session_end)

        end_of_day_local = created_at_local.replace(
            hour=session_end_time.hour,
            minute=session_end_time.minute,
            second=0,
            microsecond=0,
        )

        four_hours_local = created_at_local + timedelta(hours=4)

        # If created before trading end, cap at end of trading day
        if created_at_local < end_of_day_local:
            target_expiry_local = min(four_hours_local, end_of_day_local)
        else:
            # If created after trading hours
            target_expiry_local = four_hours_local

        # Return as naive UTC datetime (standard in DB DateTime columns)
        return target_expiry_local.astimezone(timezone.utc).replace(tzinfo=None)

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
