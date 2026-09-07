"""User-related models."""

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.base import Base


class UserSettings(Base):
    """User preferences and settings."""
    __tablename__ = "user_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Trading settings
    risk_per_trade: Mapped[float] = mapped_column(Float, default=0.02)
    max_positions: Mapped[int] = mapped_column(Integer, default=5)
    leverage: Mapped[int] = mapped_column(Integer, default=3)

    # Auto-approve threshold (0.0 = disabled, 0.85 = high confidence)
    auto_approve_threshold: Mapped[float] = mapped_column(Float, default=0.0)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    def __repr__(self) -> str:
        return f"<UserSettings(id={self.id}, risk={self.risk_per_trade})>"
