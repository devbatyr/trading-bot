"""Trading mode (ACTIVE / QUIET) resolution shared by all services.

Single source of truth: a manual override stored in ``system_state['trading_mode']`` wins,
otherwise the mode follows the configured trading session in ``trading_timezone``.
"""

from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from shared.config import get_config
from shared.database import get_db
from shared.logger import get_logger
from shared.models import SystemState

logger = get_logger(__name__)

MANUAL_SOURCES = ("manual_api", "manual_telegram")


def _parse_time(time_str: str) -> time:
    hour, minute = map(int, time_str.split(":"))
    return time(hour, minute)


def get_auto_mode(now: Optional[datetime] = None) -> str:
    """Mode purely from the session schedule (no override)."""
    config = get_config()
    tz = ZoneInfo(config.trading_timezone)
    now = now.astimezone(tz) if now else datetime.now(tz)
    start = _parse_time(config.trading_session_start)
    end = _parse_time(config.trading_session_end)
    return "active" if start <= now.time() <= end else "quiet"


def next_session_start(now: Optional[datetime] = None) -> datetime:
    """Next start of the trading session (aware datetime in trading_timezone)."""
    config = get_config()
    tz = ZoneInfo(config.trading_timezone)
    now = now.astimezone(tz) if now else datetime.now(tz)
    start = _parse_time(config.trading_session_start)
    candidate = now.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def clear_override(db) -> None:
    """Reset the stored mode to auto (caller commits)."""
    state = db.query(SystemState).filter(SystemState.key == "trading_mode").first()
    if state:
        state.value = {"mode": get_auto_mode(), "source": "auto", "override_until": None}


def get_manual_override() -> Optional[str]:
    """Active manual override mode, or None. Expired overrides are cleared."""
    try:
        with get_db() as db:
            state = db.query(SystemState).filter(SystemState.key == "trading_mode").first()
            if not state or not state.value:
                return None

            override_until = state.value.get("override_until")
            source = state.value.get("source", "auto")
            if source not in MANUAL_SOURCES:
                return None

            if override_until:
                until = datetime.fromisoformat(override_until)
                if until.tzinfo is None:
                    until = until.replace(tzinfo=timezone.utc)
                else:
                    until = until.astimezone(timezone.utc)
                if until > datetime.now(timezone.utc):
                    return state.value.get("mode", "active")
                clear_override(db)
                db.commit()
                logger.info("Manual override expired, reverted to auto")
                return None

            return state.value.get("mode", "active")  # indefinite override
    except Exception as e:
        logger.error("Failed to check manual override", error=str(e))
    return None


def get_current_mode() -> str:
    """Current mode: manual override first, then the session schedule."""
    return get_manual_override() or get_auto_mode()
