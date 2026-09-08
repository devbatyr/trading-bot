"""Mode router for trading session control."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from shared.database import get_db
from shared.logger import get_logger
from shared.models import SystemState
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
