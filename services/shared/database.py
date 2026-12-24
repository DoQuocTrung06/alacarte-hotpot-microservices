"""Shared database utilities for all services."""

from collections.abc import Callable, Generator

from sqlalchemy import Engine, StaticPool, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import Pool
from sqlalchemy.sql.schema import MetaData

from shared.database_settings import DatabaseSettingsProtocol


def create_engine_from_settings(
    settings: DatabaseSettingsProtocol,
    *,
    poolclass: type[Pool] | None = None,
    pool_pre_ping: bool = True,
    echo: bool = False,
) -> Engine:
    """Create SQLAlchemy engine with appropriate pooling for SQLite or PostgreSQL.

    Uses StaticPool only for in-memory SQLite; PostgreSQL uses SQLAlchemy's
    default QueuePool so concurrent requests do not share a single connection.
    """
    database_url = settings.DATABASE_URL
    is_sqlite = database_url.startswith("sqlite")
    is_memory_sqlite = is_sqlite and ":memory:" in database_url

    if is_memory_sqlite:
        return create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            poolclass=poolclass or StaticPool,
            pool_pre_ping=pool_pre_ping,
            echo=echo,
        )

    if is_sqlite:
        if poolclass is not None:
            return create_engine(
                database_url,
                connect_args={"check_same_thread": False},
                poolclass=poolclass,
                pool_pre_ping=pool_pre_ping,
                echo=echo,
            )
        return create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=pool_pre_ping,
            echo=echo,
        )

    if poolclass is not None:
        return create_engine(
            database_url,
            poolclass=poolclass,
            pool_pre_ping=pool_pre_ping,
            echo=echo,
        )

    return create_engine(
        database_url,
        pool_pre_ping=pool_pre_ping,
        echo=echo,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create session factory bound to engine."""
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def create_get_db(
    session_factory: sessionmaker[Session],
) -> Callable[[], Generator[Session, None, None]]:
    """Create FastAPI dependency yielding database sessions."""

    def get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    return get_db


_SCHEMA_INIT_LOCK_KEY = 42_000_001


def init_db(base_metadata: MetaData, engine: Engine) -> None:
    """Initialize database tables from metadata, serialized on PostgreSQL."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _SCHEMA_INIT_LOCK_KEY},
            )
            base_metadata.create_all(bind=conn)
        return
    base_metadata.create_all(bind=engine)


class Base(DeclarativeBase):
    """Shared declarative base class for services that opt into it."""

    pass
