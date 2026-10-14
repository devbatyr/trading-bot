"""Mode router for trading session control."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from shared.database import get_db
from shared.logger import get_logger
from shared.models import SystemState
from shared import session_mode
from shared.config import get_config
from api_gateway.mq import publish_mode_changed

router = APIRouter()
logger = get_logger(__name__)


class ModeRequest(BaseModel):
    mode: str  # active | quiet
    until: Optional[datetime] = None


class ModeResponse(BaseModel):
    mode: str
    source: str
    override_until: Optional[str] = None


@router.post("", response_model=ModeResponse)
async def set_mode(request: ModeRequest):
    """Set trading mode manually (active or quiet)."""
    if request.mode not in ("active", "quiet"):
        raise HTTPException(status_code=400, detail="Mode must be 'active' or 'quiet'")

    try:
        with get_db() as db:
            state = (
                db.query(SystemState).filter(SystemState.key == "trading_mode").first()
            )
            if not state:
                state = SystemState(key="trading_mode", value={})
                db.add(state)

            state.value = {
                "mode": request.mode,
                "source": "manual_api",
                "override_until": request.until.isoformat() if request.until else None,
            }
            db.commit()

        # Publish event to notify signal-generator
        await publish_mode_changed(
            mode=request.mode,
            source="manual_api",
            override_until=request.until,
        )

        logger.info("Mode changed via API", mode=request.mode)

        return ModeResponse(
            mode=request.mode,
            source="manual_api",
            override_until=request.until.isoformat() if request.until else None,
        )

    except Exception as e:
        logger.error("Failed to set mode", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


class ResumeResponse(BaseModel):
    mode: str  # mode that is in effect after the override is removed (by schedule)
    source: str
    next_session_start: Optional[str] = None  # ISO, trading timezone; only when mode is quiet
    timezone: str


@router.post("/resume", response_model=ResumeResponse)
async def resume_schedule():
    """Remove the manual override and return to the session schedule."""
    try:
        with get_db() as db:
            session_mode.clear_override(db)
            db.commit()

        mode = session_mode.get_auto_mode()
        await publish_mode_changed(mode=mode, source="auto", override_until=None)
        logger.info("Manual override removed via API, mode follows schedule", mode=mode)

        return ResumeResponse(
            mode=mode,
            source="auto",
            next_session_start=session_mode.next_session_start().isoformat() if mode == "quiet" else None,
            timezone=get_config().trading_timezone,
        )
    except Exception as e:
        logger.error("Failed to resume schedule", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.get("", response_model=ModeResponse)
async def get_mode():
    """Get current trading mode."""
    try:
        with get_db() as db:
            state = (
                db.query(SystemState).filter(SystemState.key == "trading_mode").first()
            )
            if not state or not state.value:
                return ModeResponse(mode="active", source="auto", override_until=None)

            return ModeResponse(
                mode=state.value.get("mode", "active"),
                source=state.value.get("source", "auto"),
                override_until=state.value.get("override_until"),
            )
    except Exception as e:
        logger.error("Failed to get mode", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
