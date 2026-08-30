"""Dependencies for FastAPI."""

from collections.abc import Generator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from shared.database import get_db as _get_db


def get_db() -> Generator[Session, None, None]:
    """Get database session."""
    with _get_db() as db:
        yield db


DBDep = Annotated[Session, Depends(get_db)]
