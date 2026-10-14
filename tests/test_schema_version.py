"""Schema is owned by alembic; services only verify the revision at start-up."""

import re
from pathlib import Path

import pytest
from sqlalchemy import text

VERSIONS = Path(__file__).resolve().parents[1] / "services" / "api-gateway" / "alembic" / "versions"


def _alembic_head() -> str:
    revisions, downs = set(), set()
    for f in VERSIONS.glob("*.py"):
        src = f.read_text()
        revisions.add(re.search(r'^revision: str = "([^"]+)"', src, re.M).group(1))
        down = re.search(r'^down_revision: .*= "([^"]+)"', src, re.M)
        if down:
            downs.add(down.group(1))
    (head,) = revisions - downs
    return head


def test_expected_revision_matches_alembic_head():
    from shared.database import EXPECTED_SCHEMA_REVISION

    assert EXPECTED_SCHEMA_REVISION == _alembic_head()


def _set_version(engine, value):
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS alembic_version"))
        if value is not None:
            c.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            c.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": value})


def test_ensure_schema_ready(db):
    from shared.database import EXPECTED_SCHEMA_REVISION, SchemaNotReadyError, ensure_schema_ready, get_engine

    engine = get_engine()
    _set_version(engine, EXPECTED_SCHEMA_REVISION)
    ensure_schema_ready(timeout_seconds=0)

    _set_version(engine, "001")
    with pytest.raises(SchemaNotReadyError, match="alembic upgrade head"):
        ensure_schema_ready(timeout_seconds=0)

    _set_version(engine, None)  # no alembic_version table at all
    with pytest.raises(SchemaNotReadyError):
        ensure_schema_ready(timeout_seconds=0)


def test_services_do_not_create_tables():
    root = Path(__file__).resolve().parents[1]
    offenders = [str(p) for p in root.glob("services/*/src/**/*.py") if "create_all" in p.read_text()]
    assert offenders == []
