"""Safe, table-scoped, read-only SQL validator and executor."""

from decimal import Decimal
import logging
import re
from typing import Any, Dict, List, Set, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.core.config import get_settings
from app.core.schemas import TablePreview
from app.db.connection import ensure_readonly_grants, get_readonly_engine, get_write_engine

logger = logging.getLogger(__name__)

# Remember legacy dataset tables that cannot be granted to READONLY_DB_URL by INGEST_DB_URL
# so repeat queries skip 2 wasted failed permission round-trips per call.
_legacy_fallback_tables: Set[str] = set()


def clear_table_permission_cache(table_name: str) -> None:
    _legacy_fallback_tables.discard(table_name.lower())

FORBIDDEN_KEYWORDS = re.compile(
    r"\b("
    r"insert|update|delete|drop|alter|create|truncate|grant|revoke|"
    r"replace|merge|call|execute|exec|copy|vacuum|analyze|reindex|"
    r"attach|detach|pragma|set|reset|listen|notify|dblink|pg_sleep|"
    r"pg_read_file|pg_ls_dir|lo_import|lo_export"
    r")\b",
    re.IGNORECASE,
)

FORBIDDEN_SCHEMAS = re.compile(
    r"\b(information_schema|pg_catalog|pg_toast|sqlite_master|sqlite_schema)\b",
    re.IGNORECASE,
)

INTERNAL_TABLES = {"datasets", "chat_sessions", "chat_messages", "dashboard_items", "alert_rules"}


class SQLSecurityError(ValueError):
    """Raised when generated SQL fails read-only or table-scope validation."""


def _strip_sql_comments(sql: str) -> str:
    # Remove block comments /* ... */
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    # Remove line comments -- ...
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql.strip()


def _strip_string_literals(sql: str) -> str:
    # Replace single-quoted string literals with empty placeholder to avoid false positives
    return re.sub(r"'(?:''|[^'])*'", "''", sql)


def _extract_cte_names(cleaned_sql: str) -> Set[str]:
    cte_names: Set[str] = set()
    # Matches WITH name AS ( ... ), other_name AS ( ... )
    for match in re.finditer(r"(?:\bwith\b|,)\s*(?:recursive\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\s+as\s*\(", cleaned_sql, re.IGNORECASE):
        cte_names.add(match.group(1).lower())
    return cte_names


def _extract_referenced_tables(cleaned_sql: str) -> Set[str]:
    tables: Set[str] = set()
    # Look for FROM <table> and JOIN <table> (ignores subqueries starting with "(")
    pattern = re.compile(
        r"\b(?:from|join)\s+(?!\()([a-zA-Z_\"][a-zA-Z0-9_.\"]*)",
        re.IGNORECASE,
    )
    for match in pattern.finditer(cleaned_sql):
        raw = match.group(1).replace('"', "").strip().lower()
        # Strip optional public. schema prefix
        if raw.startswith("public."):
            raw = raw.split(".", 1)[1]
        elif "." in raw:
            raise SQLSecurityError(f"Access to schema-qualified table '{raw}' is not allowed.")
        tables.add(raw)
    return tables


def _validate_with_sqlglot(sql: str, allowed_table: str) -> str | None:
    """Use sqlglot AST parsing when installed for airtight single-SELECT table scoping."""
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        return None

    parsed = sqlglot.parse(sql, read="postgres")
    if len(parsed) != 1 or parsed[0] is None:
        raise SQLSecurityError("Exactly one SQL statement is allowed.")

    tree = parsed[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery, exp.CTE)):
        raise SQLSecurityError("Only SELECT or WITH (CTE) queries are allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
    allowed_lower = allowed_table.lower()
    real_tables = set()

    for tbl in tree.find_all(exp.Table):
        name = (tbl.name or "").lower()
        schema = (tbl.db or "").lower()
        if not name or name in cte_names:
            continue
        if schema and schema != "public":
            raise SQLSecurityError(f"Access to schema '{schema}' is not allowed.")
        if name in INTERNAL_TABLES:
            raise SQLSecurityError(f"Access to internal table '{name}' is not allowed.")
        if name != allowed_lower:
            raise SQLSecurityError(
                f"Query references unauthorized table '{name}'. Only '{allowed_table}' is permitted."
            )
        real_tables.add(name)

    if not real_tables:
        raise SQLSecurityError(f"Query must reference the active dataset table '{allowed_table}'.")

    return sql.strip()


def validate_sql_query(sql: str, allowed_table: str) -> str:
    """Validate that sql is a single SELECT/WITH query scoped only to allowed_table."""
    if not sql or not sql.strip():
        raise SQLSecurityError("SQL query is empty.")

    without_comments = _strip_sql_comments(sql)
    # Allow a single trailing semicolon, block stacked statements
    stripped = without_comments.rstrip()
    if stripped.endswith(";"):
        stripped = stripped[:-1].rstrip()
    if ";" in stripped:
        raise SQLSecurityError("Multiple SQL statements are not allowed.")

    unquoted = _strip_string_literals(stripped)

    if not re.match(r"^\s*(select|with)\b", unquoted, re.IGNORECASE):
        raise SQLSecurityError("Only SELECT or WITH (CTE) queries are allowed.")

    forbidden_match = FORBIDDEN_KEYWORDS.search(unquoted)
    if forbidden_match:
        raise SQLSecurityError(f"Forbidden SQL keyword detected: '{forbidden_match.group(1)}'.")

    schema_match = FORBIDDEN_SCHEMAS.search(unquoted)
    if schema_match:
        raise SQLSecurityError(f"Access to system catalog '{schema_match.group(1)}' is not allowed.")

    # Prefer sqlglot AST validation when available
    ast_validated = _validate_with_sqlglot(stripped, allowed_table)
    if ast_validated is not None:
        return ast_validated

    allowed_lower = allowed_table.lower()
    cte_names = _extract_cte_names(unquoted)
    referenced = _extract_referenced_tables(unquoted)

    if not referenced:
        raise SQLSecurityError(f"Query must reference the active dataset table '{allowed_table}'.")

    for tbl in referenced:
        if tbl in cte_names:
            continue
        if tbl in INTERNAL_TABLES:
            raise SQLSecurityError(f"Access to internal table '{tbl}' is not allowed.")
        if tbl != allowed_lower:
            raise SQLSecurityError(
                f"Query references unauthorized table '{tbl}'. Only '{allowed_table}' is permitted."
            )

    return stripped


def _json_safe(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and (np.isnan(value) or np.isinf(value)):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (Decimal,)):
        return round(float(value), 4)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return round(float(value), 4)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def dataframe_to_preview(df: pd.DataFrame, max_rows: int = 50, truncated: bool = False) -> TablePreview:
    preview_df = df.head(max_rows)
    columns = [str(c) for c in preview_df.columns]
    rows: List[Dict[str, Any]] = [
        {str(k): _json_safe(v) for k, v in rec.items()}
        for rec in preview_df.to_dict(orient="records")
    ]
    return TablePreview(
        columns=columns,
        rows=rows,
        returned_rows=len(df),
        truncated=truncated,
    )


def _is_permission_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "insufficientprivilege" in msg
        or "insufficient privilege" in msg
        or "permission denied" in msg
    )


def _run_select_on_engine(engine, safe_sql: str, row_cap: int, timeout_ms: int) -> Tuple[List[str], list]:
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            # Enforce engine-level read-only lock & timeout even behind Supabase poolers
            conn.execute(text("SET LOCAL transaction_read_only = on"))
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
        result = conn.execute(text(safe_sql))
        columns = list(result.keys())
        fetched = result.fetchmany(row_cap + 1)
    return columns, fetched


def execute_readonly_sql(
    sql: str,
    allowed_table: str,
    max_rows: int | None = None,
) -> Tuple[pd.DataFrame, TablePreview, str]:
    """Validate and execute read-only SQL with row cap, timeout, and permission self-healing."""
    settings = get_settings()
    row_cap = max_rows if max_rows is not None else settings.max_sql_rows
    timeout_ms = int(settings.sql_timeout_ms)
    safe_sql = validate_sql_query(sql, allowed_table)
    ro_engine = get_readonly_engine()

    tbl_key = allowed_table.lower()
    if tbl_key in _legacy_fallback_tables:
        columns, fetched = _run_select_on_engine(get_write_engine(), safe_sql, row_cap, timeout_ms)
    else:
        try:
            columns, fetched = _run_select_on_engine(ro_engine, safe_sql, row_cap, timeout_ms)
        except Exception as exc:
            if not (_is_permission_error(exc) and allowed_table.startswith("dataset_")):
                raise
            logger.warning(
                "Read-only SELECT permission denied on '%s'; attempting auto-grant self-heal: %s",
                allowed_table,
                exc,
            )
            # Step 1: auto-grant SELECT to the actual READONLY_DB_URL role and retry
            granted = ensure_readonly_grants(allowed_table)
            if granted > 0:
                try:
                    columns, fetched = _run_select_on_engine(ro_engine, safe_sql, row_cap, timeout_ms)
                except Exception as retry_exc:
                    if not _is_permission_error(retry_exc):
                        raise
                    exc = retry_exc
                else:
                    granted = -1  # sentinel: succeeded on retry!

            if granted != -1:
                # Step 2: only for validated SELECT/WITH on dataset_* tables (e.g. legacy table
                # owned by postgres instead of analyst_ingest), execute inside an engine-enforced
                # READ ONLY transaction with strict statement_timeout.
                _legacy_fallback_tables.add(tbl_key)
                logger.warning(
                    "Falling back to READ ONLY transaction for validated query on legacy table '%s' (cached).",
                    allowed_table,
                )
                columns, fetched = _run_select_on_engine(get_write_engine(), safe_sql, row_cap, timeout_ms)

    truncated = len(fetched) > row_cap
    if truncated:
        fetched = fetched[:row_cap]

    df = pd.DataFrame(fetched, columns=columns)
    preview = dataframe_to_preview(df, max_rows=50, truncated=truncated)
    return df, preview, safe_sql
