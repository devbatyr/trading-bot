"""Base event schema."""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class BaseEvent(BaseModel):
    """Base class for all events."""

    event_id: UUID = Field(default_factory=uuid4)
    event_type: Literal["base"] = "base"
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    version: str = "1.0"

    class Config:
        json_encoders = {
            datetime: lambda v: v.isoformat(),
            UUID: lambda v: str(v),
        }
