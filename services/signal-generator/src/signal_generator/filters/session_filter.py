"""Session and liquidity time-of-day filter."""

from datetime import datetime, timezone
from typing import Optional


class SessionLiquidityFilter:
    """Adjusts signal requirements based on time of day and market session."""

    @staticmethod
    def get_session_adjustment(dt: Optional[datetime] = None) -> tuple[float, str]:
        """Check current UTC hour and return (threshold_adjustment, description).

        Positive adjustment increases the required minimum confidence.
        """
        now = dt or datetime.now(timezone.utc)
        hour = now.hour

        # London & NY sessions overlap (08:00 - 18:00 UTC): Peak liquidity
        if 8 <= hour <= 18:
            return 0.0, "High liquidity session (London/NY overlap) - standard threshold"

        # NY late / Asia early (18:00 - 22:00 UTC): Moderate liquidity
        elif 18 < hour <= 22:
            return 3.0, "Moderate liquidity session - slight threshold boost (+3)"

        # Asia night / Off-peak (22:00 - 08:00 UTC): Low liquidity & chop risk
        else:
            return 6.0, "Off-peak low liquidity window - elevated confidence requirement (+6)"
