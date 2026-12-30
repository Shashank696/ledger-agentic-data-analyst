"""Dual-role SQLAlchemy engine management (Write role vs. Read-Only role) with auto-grant self-healing."""

from functools import lru_cache
import logging
import re
from typing import Generator, List, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_SAFE_IDENT = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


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


def extract_pg_role_name(db_url: Optional[str]) -> Optional[str]:
    """Extract the base PostgreSQL role name from a URL (handles Supabase pooler 'role.project_ref')."""
    if not db_url or not db_url.startswith("postgresql"):
        return None
    try:
        username = make_url(db_url).username
    except Exception:
        return None
    if not username:
        return None
    # Supabase Session/Transaction pooler usernames look like: analyst_readonly.<project_ref>
    base_role = username.split(".", 1)[0].strip()
    if _SAFE_IDENT.match(base_role):
        return base_role
    return None


def get_readonly_role_name() -> Optional[str]:
    return extract_pg_role_name(get_settings().readonly_db_url)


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


def ensure_readonly_grants(table_name: Optional[str] = None) -> int:
    """Grant SELECT on dataset_* table(s) to the active READONLY_DB_URL role.

    Safe and idempotent: works for ANY role name (not just 'analyst_readonly')
    and never crashes if a legacy table is owned by a different admin role.
    Returns number of tables granted.
    """
    settings = get_settings()
    if not settings.uses_separate_db_roles:
        return 0
    write_engine = get_write_engine()
    if write_engine.dialect.name != "postgresql":
        return 0

    ro_role = get_readonly_role_name()
    if not ro_role or not _SAFE_IDENT.match(ro_role):
        return 0

    write_role = extract_pg_role_name(settings.ingest_db_url)
    if write_role == ro_role:
        return 0

    tables_to_grant: List[str] = []
    if table_name:
        if table_name.startswith("dataset_") and _SAFE_IDENT.match(table_name):
            tables_to_grant.append(table_name)
    else:
        try:
            with write_engine.connect() as conn:
                rows = conn.execute(text("SELECT table_name FROM datasets")).fetchall()
                tables_to_grant = [
                    str(r[0]) for r in rows
                    if r[0] and str(r[0]).startswith("dataset_") and _SAFE_IDENT.match(str(r[0]))
                ]
        except Exception as exc:
            logger.warning("Could not enumerate datasets for readonly grants: %s", exc)
            return 0

    granted = 0
    for tbl in tables_to_grant:
        try:
            with write_engine.begin() as conn:
                conn.execute(text(f'GRANT SELECT ON TABLE "{tbl}" TO "{ro_role}"'))
            granted += 1
        except Exception as exc:
            logger.warning("Auto-grant SELECT on '%s' to '%s' skipped: %s", tbl, ro_role, exc)

    if granted:
        logger.info("Granted SELECT on %d dataset table(s) to role '%s'.", granted, ro_role)
    return granted


def check_db_health() -> dict:
    try:
        engine = get_write_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "dialect": engine.dialect.name}
    except Exception as exc:
        logger.warning("Database health check failed: %s", exc)
        return {"status": "error", "detail": str(exc)}


def check_readonly_health() -> dict:
    ro_role = get_readonly_role_name()
    try:
        engine = get_readonly_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "dialect": engine.dialect.name, "role": ro_role}
    except Exception as exc:
        logger.warning("Read-only database health check failed: %s", exc)
        return {"status": "error", "role": ro_role, "detail": str(exc)}
