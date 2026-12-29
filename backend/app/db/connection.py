"""Dual-role SQLAlchemy engine management (Write role vs. Read-Only role)."""

from functools import lru_cache
import logging
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _build_engine(db_url: str, *, readonly: bool = False) -> Engine:
    is_sqlite = db_url.startswith("sqlite")
    connect_args = {}
    engine_kwargs = {
        "pool_pre_ping": True,
        "future": True,
    }

    if is_sqlite:
        connect_args["check_same_thread"] = False
    else:
        engine_kwargs["pool_size"] = 5
        engine_kwargs["max_overflow"] = 5
        engine_kwargs["pool_recycle"] = 1800
        # Helpful for Neon/Supabase pooled connections
        if readonly:
            connect_args["options"] = "-c default_transaction_read_only=on"

    engine = create_engine(db_url, connect_args=connect_args, **engine_kwargs)

    if is_sqlite and readonly:
        @event.listens_for(engine, "connect")
        def _set_sqlite_query_only(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA query_only = ON")
            cursor.close()

    return engine


def _require_db_url(url: str | None, label: str) -> str:
    if not url:
        raise RuntimeError(
            f"{label} is not configured. Set INGEST_DB_URL and READONLY_DB_URL "
            "(or DATABASE_URL for local dev) in backend/.env."
        )
    return url


@lru_cache
def get_write_engine() -> Engine:
    settings = get_settings()
    url = _require_db_url(settings.ingest_db_url, "INGEST_DB_URL")
    return _build_engine(url, readonly=False)


@lru_cache
def get_readonly_engine() -> Engine:
    settings = get_settings()
    url = _require_db_url(settings.readonly_db_url, "READONLY_DB_URL")
    return _build_engine(url, readonly=True)


def get_write_session() -> Generator[Session, None, None]:
    session_factory = sessionmaker(bind=get_write_engine(), autoflush=False, autocommit=False)
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


def create_write_session() -> Session:
    session_factory = sessionmaker(bind=get_write_engine(), autoflush=False, autocommit=False)
    return session_factory()


def check_db_health() -> dict:
    try:
        engine = get_write_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "dialect": engine.dialect.name}
    except Exception as exc:
        logger.warning("Database health check failed: %s", exc)
        return {"status": "error", "detail": str(exc)}
