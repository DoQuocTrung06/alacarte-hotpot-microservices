"""Unit tests for shared database engine helpers and serialized schema init."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import pytest
from sqlalchemy import Column, Engine, Integer, MetaData, Table, create_engine, inspect
from sqlalchemy.pool import StaticPool

from shared.database import _SCHEMA_INIT_LOCK_KEY, init_db

pytestmark = pytest.mark.unit


class _StubDialect:
    """Minimal SQLAlchemy dialect stub exposing only dialect name."""

    name = "postgresql"


class _StubConnection:
    """Minimal connection recording executed SQL statements in order."""

    def __init__(self, events: list[str]) -> None:
        """Initialize recorded execution state."""
        self.events = events
        self.executed: list[tuple[str, object]] = []

    def execute(self, statement: object, parameters: object = None) -> None:
        """Record an executed SQL statement and parameters."""
        self.events.append("execute")
        self.executed.append((str(statement), parameters))


class _StubEngine:
    """Minimal PostgreSQL engine stub yielding a shared transaction connection."""

    dialect = _StubDialect()

    def __init__(self, conn: _StubConnection) -> None:
        """Bind stub engine to a pre-created stub connection."""
        self.conn = conn
        self.begin_calls = 0

    @contextmanager
    def begin(self) -> Iterator[_StubConnection]:
        """Yield the stub connection inside a fake transaction context."""
        self.begin_calls += 1
        yield self.conn


class _StubMetaData:
    """Minimal MetaData stub verifying create_all binds to the locked connection."""

    def __init__(self, events: list[str]) -> None:
        """Initialize bind target tracking."""
        self.events = events
        self.bound_target: object = None

    def create_all(self, bind: object) -> None:
        """Record create_all invocation ordering and bind target."""
        self.events.append("create_all")
        self.bound_target = bind


def test_init_db_creates_tables_on_sqlite() -> None:
    """Verify init_db creates metadata tables on an in-memory SQLite engine."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata = MetaData()
    Table("sample_items", metadata, Column("id", Integer, primary_key=True))

    init_db(metadata, engine)

    assert inspect(engine).has_table("sample_items") is True


def test_init_db_serializes_postgresql_with_advisory_lock() -> None:
    """Verify PostgreSQL schema init acquires pg_advisory_xact_lock before create_all."""
    events: list[str] = []
    stub_conn = _StubConnection(events)
    stub_engine = _StubEngine(stub_conn)
    stub_metadata = _StubMetaData(events)

    init_db(cast("MetaData", stub_metadata), cast("Engine", stub_engine))

    assert stub_engine.begin_calls == 1
    assert events == ["execute", "create_all"]
    assert stub_metadata.bound_target is stub_conn
    assert stub_conn.executed == [
        ("SELECT pg_advisory_xact_lock(:key)", {"key": _SCHEMA_INIT_LOCK_KEY})
    ]
