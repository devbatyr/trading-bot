"""Datetime normalisation for values read from the database.

The models declare naive-UTC ``DateTime`` columns, but columns created by alembic migrations are
``TIMESTAMP WITH TIME ZONE``, so Postgres hands back timezone-aware values. Comparing or subtracting
those with ``datetime.utcnow()`` raises ``TypeError``. Run DB datetimes through :func:`to_naive_utc`
before doing arithmetic in Python.
"""

from datetime import datetime, timezone
from typing import Optional


def to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Aware -> naive UTC; naive is assumed to be UTC already; None stays None."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def utcnow_naive() -> datetime:
    """Current UTC time as naive datetime (the project's DB convention)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_epoch_seconds(dt: datetime) -> float:
    """Epoch seconds of a DB datetime. Naive values are UTC (``.timestamp()`` would treat them as local time)."""
    return to_naive_utc(dt).replace(tzinfo=timezone.utc).timestamp()
