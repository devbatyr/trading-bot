"""Test bootstrap: make service packages importable and use a throwaway SQLite database.

Run from the repository root (needs the services' dependencies installed, see docs/development.md):

    python -m pytest tests -q
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for src in [ROOT / "shared" / "src", *sorted((ROOT / "services").glob("*/src"))]:
    sys.path.insert(0, str(src))

_db_file = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_db_file}"
os.environ["DRY_RUN"] = "true"
os.environ["TRADING_TIMEZONE"] = "Asia/Almaty"
os.environ["TRADING_SESSION_START"] = "09:00"
os.environ["TRADING_SESSION_END"] = "18:00"

# Models use PostgreSQL JSONB; render it as JSON on SQLite.
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402


@compiles(JSONB, "sqlite")
def _jsonb_as_json(type_, compiler, **kw):  # pragma: no cover
    return "JSON"


from sqlalchemy import BigInteger  # noqa: E402


@compiles(BigInteger, "sqlite")
def _bigint_as_integer(type_, compiler, **kw):  # pragma: no cover
    return "INTEGER"  # SQLite only auto-increments INTEGER primary keys


import pytest  # noqa: E402


@pytest.fixture()
def db():
    """Fresh schema for every test."""
    from shared.database import get_engine, get_db
    from shared.models.base import Base
    import shared.models  # noqa: F401

    engine = get_engine()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield get_db


@pytest.fixture(autouse=True)
def _active_mode(monkeypatch):
    """Default to ACTIVE so tests do not depend on wall-clock vs. session hours; tests override it."""
    import shared.session_mode as sm
    import order_executor.consumer as oc

    monkeypatch.setattr(oc, "get_current_mode", lambda: "active")
    yield sm
