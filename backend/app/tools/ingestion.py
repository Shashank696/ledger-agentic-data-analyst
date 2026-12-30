"""Safe CSV/Excel ingestion, cleaning, type inference, and schema profiling."""

import csv
from io import BytesIO, StringIO
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

logger = logging.getLogger(__name__)

import numpy as np
import pandas as pd
from sqlalchemy import Boolean, Date, DateTime, Float, Integer, MetaData, Table, Column as SAColumn, Text, insert

from app.core.config import get_settings
from app.core.schemas import ColumnMeta, DataQualityReport
from app.db.connection import get_write_engine
from app.tools.semantics import detect_is_identifier, is_measurable_numeric
from app.tools.sheet_structure import analyze_sheet_structure, detect_header_row_smart, serialize_blocks_summary

ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}
CSV_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
CURRENCY_SYMBOLS = ("₹", "$", "€", "£", "¥")
CURRENCY_REGEX = re.compile(r"^\s*([₹$€£¥]|INR|USD|EUR|GBP)?\s*-?\s*[\d,]+(?:\.\d+)?\s*$", re.IGNORECASE)
RESERVED_SQL_WORDS = {
    "select", "from", "where", "group", "order", "by", "limit", "offset",
    "table", "user", "index", "date", "time", "value", "values", "key",
    "primary", "foreign", "join", "left", "right", "inner", "outer", "on",
    "as", "and", "or", "not", "null", "true", "false", "case", "when", "then",
    "end", "sum", "avg", "count", "min", "max", "all", "distinct", "having",
}
TRUE_VALUES = {"true", "yes", "y", "1", "t"}
FALSE_VALUES = {"false", "no", "n", "0", "f"}


def sanitize_identifier(raw: str, fallback: str = "col") -> str:
    """Convert an arbitrary header into a safe snake_case SQL identifier."""
    text = str(raw).strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        text = fallback
    if text[0].isdigit():
        text = f"c_{text}"
    if text in RESERVED_SQL_WORDS:
        text = f"{text}_col"
    return text[:58]


def deduplicate_headers(raw_headers: List[Any]) -> Tuple[List[str], List[str]]:
    originals: List[str] = []
    cleaned: List[str] = []
    seen: Dict[str, int] = {}

    for idx, raw in enumerate(raw_headers):
        orig = str(raw).strip() if pd.notna(raw) and str(raw).strip() else f"Column {idx + 1}"
        base = sanitize_identifier(orig, fallback=f"col_{idx + 1}")
        count = seen.get(base, 0)
        seen[base] = count + 1
        final_name = base if count == 0 else f"{base}_{count + 1}"
        originals.append(orig)
        cleaned.append(final_name)

    return originals, cleaned


def list_excel_sheets(content: bytes) -> List[str]:
    excel = pd.ExcelFile(BytesIO(content))
    return [str(s) for s in excel.sheet_names]


def _detect_header_row(raw_df: pd.DataFrame) -> int:
    return detect_header_row_smart(raw_df)


def _read_raw_matrix(
    content: bytes,
    filename: str,
    sheet_name: Optional[str] = None,
) -> Tuple[pd.DataFrame, str, Optional[str], List[str]]:
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: .csv, .xlsx, .xls")

    available_sheets: List[str] = []
    chosen_sheet: Optional[str] = None
    detected_encoding = "binary/excel"

    if ext == ".csv":
        decoded_text = None
        last_err = None
        for enc in CSV_ENCODINGS:
            try:
                decoded_text = content.decode(enc)
                detected_encoding = enc
                break
            except UnicodeDecodeError as exc:
                last_err = exc
        if decoded_text is None:
            raise ValueError(f"Could not decode CSV file: {last_err}")
        # Fast C parser path for clean/large CSVs (50k+ rows in ~0.2s)
        try:
            raw_df = pd.read_csv(
                StringIO(decoded_text),
                header=None,
                dtype=str,
                keep_default_na=False,
                low_memory=False,
            )
            if raw_df.empty:
                raise ValueError("Uploaded file contains no rows.")
        except Exception:
            # Fallback for jagged preamble title rows before headers
            parsed_rows = list(csv.reader(StringIO(decoded_text)))
            if not parsed_rows:
                raise ValueError("Uploaded file contains no rows.")
            max_cols = max(len(r) for r in parsed_rows)
            padded_rows = [r + [""] * (max_cols - len(r)) for r in parsed_rows]
            raw_df = pd.DataFrame(padded_rows, dtype=str)
    else:
        available_sheets = list_excel_sheets(content)
        chosen_sheet = sheet_name if sheet_name in available_sheets else available_sheets[0]
        raw_df = pd.read_excel(BytesIO(content), sheet_name=chosen_sheet, header=None, dtype=str, keep_default_na=False)

    if raw_df.empty:
        raise ValueError("Uploaded file contains no rows.")
    return raw_df, detected_encoding, chosen_sheet, available_sheets


def inspect_uploaded_structure(
    content: bytes,
    filename: str,
    sheet_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Read-only inspection returning sheets, layout classification, and extractable blocks."""
    raw_df, encoding, chosen_sheet, available_sheets = _read_raw_matrix(content, filename, sheet_name=sheet_name)
    analysis = analyze_sheet_structure(raw_df)
    return {
        "filename": filename,
        "encoding": encoding,
        "sheet_name": chosen_sheet,
        "available_sheets": available_sheets,
        "detected_layout": analysis["detected_layout"],
        "is_unstructured": analysis["is_unstructured"],
        "warnings": analysis["warnings"],
        "blocks": serialize_blocks_summary(analysis["blocks"]),
    }


def load_dataframe_from_bytes(
    content: bytes,
    filename: str,
    sheet_name: Optional[str] = None,
) -> Tuple[pd.DataFrame, str, Optional[str], int, List[str], List[str]]:
    """Return (df, encoding, chosen_sheet, header_row_idx, available_sheets, warnings)."""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: .csv, .xlsx, .xls")

    warnings: List[str] = []
    available_sheets: List[str] = []
    chosen_sheet: Optional[str] = None
    detected_encoding = "binary/excel"

    if ext == ".csv":
        decoded_text = None
        last_err = None
        for enc in CSV_ENCODINGS:
            try:
                decoded_text = content.decode(enc)
                detected_encoding = enc
                break
            except UnicodeDecodeError as exc:
                last_err = exc
        if decoded_text is None:
            raise ValueError(f"Could not decode CSV file: {last_err}")
        # Fast C parser path for clean/large CSVs (50k+ rows in ~0.2s)
        try:
            raw_df = pd.read_csv(
                StringIO(decoded_text),
                header=None,
                dtype=str,
                keep_default_na=False,
                low_memory=False,
            )
            if raw_df.empty:
                raise ValueError("Uploaded file contains no rows.")
        except Exception:
            # Fallback for jagged preamble title rows before headers
            parsed_rows = list(csv.reader(StringIO(decoded_text)))
            if not parsed_rows:
                raise ValueError("Uploaded file contains no rows.")
            max_cols = max(len(r) for r in parsed_rows)
            padded_rows = [r + [""] * (max_cols - len(r)) for r in parsed_rows]
            raw_df = pd.DataFrame(padded_rows, dtype=str)
    else:
        available_sheets = list_excel_sheets(content)
        chosen_sheet = sheet_name if sheet_name in available_sheets else available_sheets[0]
        raw_df = pd.read_excel(BytesIO(content), sheet_name=chosen_sheet, header=None, dtype=str, keep_default_na=False)

    if raw_df.empty:
        raise ValueError("Uploaded file contains no rows.")

    header_idx = _detect_header_row(raw_df)
    if header_idx > 0:
        warnings.append(f"Skipped {header_idx} preamble row(s) before detected header row.")

    headers = raw_df.iloc[header_idx].tolist()
    df = raw_df.iloc[header_idx + 1 :].copy()
    df.columns = headers
    df = df.reset_index(drop=True)

    # Convert blank strings to real NA and drop completely empty rows/cols
    df = df.replace(r"^\s*$", np.nan, regex=True)
    df = df.dropna(how="all").dropna(axis=1, how="all")

    if df.empty:
        raise ValueError("Uploaded file has headers but no data rows.")

    return df, detected_encoding, chosen_sheet, header_idx, available_sheets, warnings


def _detect_currency_symbol(series: pd.Series) -> Optional[str]:
    sample = series.dropna().astype(str).head(50)
    for val in sample:
        for sym in CURRENCY_SYMBOLS:
            if sym in val:
                return sym
        for code in ("INR", "USD", "EUR", "GBP"):
            if code in val.upper():
                return code
    return None


def _clean_and_infer_column(
    series: pd.Series, name: str, original_name: str
) -> Tuple[pd.Series, ColumnMeta]:
    non_null = series.dropna().astype(str).str.strip()
    total = len(series)
    null_count = int(series.isna().sum())

    if len(non_null) == 0:
        meta = ColumnMeta(
            name=name,
            original_name=original_name,
            inferred_type="text",
            sql_type="TEXT",
            nullable=True,
            null_count=null_count,
            null_pct=100.0 if total else 0.0,
            unique_count=0,
        )
        return series, meta

    lower_vals = non_null.str.lower()
    inferred_type = "text"
    sql_type = "TEXT"
    currency_symbol: Optional[str] = None
    cleaned: pd.Series = series.map(lambda v: str(v).strip() if pd.notna(v) else None)

    # 1. Boolean check
    unique_lower = set(lower_vals.unique())
    if unique_lower and unique_lower.issubset(TRUE_VALUES | FALSE_VALUES) and len(unique_lower) <= 2:
        # Only treat pure "0"/"1" as boolean if header hints at a flag
        if not unique_lower.issubset({"0", "1"}) or any(
            k in name for k in ("is_", "has_", "active", "flag", "paid", "verified")
        ):
            inferred_type = "boolean"
            sql_type = "BOOLEAN"
            cleaned = cleaned.map(
                lambda v: True if v and v.lower() in TRUE_VALUES else (False if v and v.lower() in FALSE_VALUES else None)
            )

    # 2. Currency check
    if inferred_type == "text":
        sym = _detect_currency_symbol(non_null)
        if sym:
            matches = non_null.apply(lambda v: bool(CURRENCY_REGEX.match(v)))
            if matches.mean() >= 0.85:
                numeric_str = (
                    cleaned.dropna()
                    .astype(str)
                    .str.replace(r"[₹$€£¥,a-zA-Z\s]", "", regex=True)
                )
                parsed_num = pd.to_numeric(numeric_str, errors="coerce")
                if parsed_num.notna().mean() >= 0.85:
                    inferred_type = "currency"
                    sql_type = "DOUBLE PRECISION"
                    currency_symbol = sym
                    cleaned = pd.Series(np.nan, index=series.index, dtype="float64")
                    cleaned.loc[parsed_num.index] = parsed_num

    # 3. Plain numeric check (integer or float)
    if inferred_type == "text":
        no_commas = non_null.str.replace(",", "", regex=False)
        parsed_num = pd.to_numeric(no_commas, errors="coerce")
        if parsed_num.notna().mean() >= 0.90:
            valid_vals = parsed_num.dropna()
            is_int = len(valid_vals) > 0 and bool((valid_vals % 1 == 0).all())
            # Keep IDs/ZIPs/phones with leading zeros as text
            has_leading_zero = non_null.str.match(r"^0\d+").any()
            if has_leading_zero and any(k in name for k in ("zip", "pin", "phone", "mobile", "code", "id")):
                inferred_type = "text"
                sql_type = "TEXT"
            elif is_int:
                inferred_type = "integer"
                sql_type = "INTEGER"
                full_num = pd.Series(pd.NA, index=series.index, dtype="Int64")
                full_num.loc[parsed_num.index] = parsed_num.round().astype("Int64")
                cleaned = full_num
            else:
                inferred_type = "float"
                sql_type = "DOUBLE PRECISION"
                full_num = pd.Series(np.nan, index=series.index, dtype="float64")
                full_num.loc[parsed_num.index] = parsed_num
                cleaned = full_num

    # 4. Date / Datetime check (only if not purely numeric/bool)
    if inferred_type == "text":
        looks_like_date = non_null.str.match(r"^\d{1,4}[-/]\d{1,2}[-/]\d{1,4}").mean() >= 0.70
        has_month_name = non_null.str.contains(
            r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b", case=False, regex=True
        ).mean() >= 0.70
        if looks_like_date or has_month_name:
            # Try ISO directly, otherwise compare DD/MM/YYYY vs MM/DD/YYYY and keep the better parse
            iso_ratio = non_null.str.match(r"^\d{4}[-/]\d{2}[-/]\d{2}").mean()
            if iso_ratio >= 0.7:
                parsed_dt = pd.to_datetime(non_null, errors="coerce")
            else:
                parsed_dmy = pd.to_datetime(non_null, errors="coerce", dayfirst=True)
                parsed_mdy = pd.to_datetime(non_null, errors="coerce", dayfirst=False)
                parsed_dt = parsed_mdy if parsed_mdy.notna().mean() > parsed_dmy.notna().mean() else parsed_dmy
            if parsed_dt.notna().mean() >= 0.85:
                has_time = bool(((parsed_dt.dropna().dt.hour != 0) | (parsed_dt.dropna().dt.minute != 0)).any())
                full_dt = pd.Series(pd.NaT, index=series.index, dtype=parsed_dt.dtype)
                full_dt.loc[parsed_dt.index] = parsed_dt
                if has_time:
                    inferred_type = "datetime"
                    sql_type = "TIMESTAMP"
                    cleaned = full_dt
                else:
                    inferred_type = "date"
                    sql_type = "DATE"
                    cleaned = full_dt.dt.date

    # Profile summary values (JSON-safe)
    non_na_cleaned = cleaned.dropna()
    null_count = int(cleaned.isna().sum())
    null_pct = round((null_count / total) * 100.0, 2) if total else 0.0
    unique_count = int(non_na_cleaned.nunique()) if len(non_na_cleaned) else 0

    def _safe_scalar(val: Any) -> Any:
        if val is None or (isinstance(val, float) and np.isnan(val)):
            return None
        if hasattr(val, "isoformat"):
            return val.isoformat()
        if isinstance(val, (np.integer,)):
            return int(val)
        if isinstance(val, (np.floating,)):
            return round(float(val), 4)
        if isinstance(val, (np.bool_,)):
            return bool(val)
        return val

    sample_values = [_safe_scalar(v) for v in non_na_cleaned.head(3).tolist()]

    # High-value addition: capture top 5 unique values for low-cardinality text columns
    top_values: List[Any] = []
    if inferred_type == "text" and 0 < unique_count <= 25:
        top_values = [_safe_scalar(v) for v in non_na_cleaned.value_counts().head(5).index.tolist()]

    min_value = None
    max_value = None
    if inferred_type in ("integer", "float", "currency", "date", "datetime") and len(non_na_cleaned) > 0:
        min_value = _safe_scalar(non_na_cleaned.min())
        max_value = _safe_scalar(non_na_cleaned.max())

    is_id = detect_is_identifier(
        name,
        inferred_type,
        unique_count,
        len(non_na_cleaned),
        sample_values=sample_values,
        min_value=min_value,
        max_value=max_value,
    )

    meta = ColumnMeta(
        name=name,
        original_name=original_name,
        inferred_type=inferred_type,  # type: ignore[arg-type]
        sql_type=sql_type,
        nullable=(null_count > 0),
        null_count=null_count,
        null_pct=null_pct,
        unique_count=unique_count,
        sample_values=sample_values,
        top_values=top_values,
        currency_symbol=currency_symbol,
        min_value=min_value,
        max_value=max_value,
        is_identifier=is_id,
    )
    return cleaned, meta


def _sa_type_for(inferred_type: str):
    if inferred_type == "integer":
        return Integer
    if inferred_type in ("float", "currency"):
        return Float
    if inferred_type == "boolean":
        return Boolean
    if inferred_type == "date":
        return Date
    if inferred_type == "datetime":
        return DateTime
    return Text


def _generate_suggested_questions(columns: List[ColumnMeta]) -> List[str]:
    num_cols = [c.name for c in columns if is_measurable_numeric(c)]
    cat_cols = [c.name for c in columns if c.inferred_type == "text" and 1 < c.unique_count <= 30]
    date_cols = [c.name for c in columns if c.inferred_type in ("date", "datetime")]

    questions: List[str] = []
    if num_cols and cat_cols:
        questions.append(f"What are the top 5 {cat_cols[0]} values by total {num_cols[0]}?")
    if num_cols and date_cols:
        questions.append(f"Show the trend of {num_cols[0]} over {date_cols[0]}.")
    if num_cols:
        questions.append(f"Give me summary statistics and outliers for {num_cols[0]}.")
    if len(num_cols) >= 2:
        questions.append(f"Is there a correlation between {num_cols[0]} and {num_cols[1]}?")
    if not questions:
        questions.append("How many rows are in this dataset and what are the key columns?")
    return questions[:4]


def _serialize_row_value(val: Any) -> Any:
    if val is None or val is pd.NA or val is pd.NaT:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if isinstance(val, (np.integer,)):
        return int(val)
    if isinstance(val, (np.floating,)):
        return float(val)
    if isinstance(val, (np.bool_,)):
        return bool(val)
    return val


def ingest_file(
    content: bytes,
    filename: str,
    sheet_name: Optional[str] = None,
    block_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Clean, profile, and load uploaded file (or chosen structured block) into dataset_<uuid>."""
    settings = get_settings()
    if len(content) > settings.max_upload_bytes:
        raise ValueError(f"File exceeds maximum size limit of {settings.max_upload_mb} MB.")

    detected_layout = "vertical"
    is_unstructured = False
    warnings: List[str] = []
    header_idx = 0

    t_start = time.perf_counter()
    if block_id:
        raw_df, encoding, chosen_sheet, available_sheets = _read_raw_matrix(content, filename, sheet_name=sheet_name)
        analysis = analyze_sheet_structure(raw_df)
        chosen = next((b for b in analysis["blocks"] if b["id"] == block_id), None)
        if not chosen:
            raise ValueError(f"Requested block '{block_id}' was not found in this sheet.")
        df_raw = chosen["dataframe"].copy()
        df_raw = df_raw.replace(r"^\s*$", np.nan, regex=True).dropna(how="all").dropna(axis=1, how="all")
        detected_layout = chosen["kind"]
        warnings.append(f"Imported structured block '{chosen['title']}' ({chosen['kind']}, rows {chosen['row_range']}).")
    else:
        # Read the file ONLY ONCE and inspect only the top 80 rows for structure/headers!
        raw_df, encoding, chosen_sheet, available_sheets = _read_raw_matrix(content, filename, sheet_name=sheet_name)
        is_large = len(raw_df) > 200
        if is_large:
            detected_layout = "vertical"
            is_unstructured = False
            structure_warnings: List[str] = []
        else:
            analysis = analyze_sheet_structure(raw_df)
            detected_layout = analysis["detected_layout"]
            is_unstructured = analysis["is_unstructured"]
            structure_warnings = analysis["warnings"]

        header_idx = _detect_header_row(raw_df)
        if header_idx > 0:
            warnings.append(f"Skipped {header_idx} preamble row(s) before detected header row.")
        headers = raw_df.iloc[header_idx].tolist()
        df_raw = raw_df.iloc[header_idx + 1 :].copy()
        df_raw.columns = headers
        df_raw = df_raw.reset_index(drop=True)
        df_raw = df_raw.replace(r"^\s*$", np.nan, regex=True).dropna(how="all").dropna(axis=1, how="all")
        if df_raw.empty:
            raise ValueError("Uploaded file has headers but no data rows.")
        warnings.extend(structure_warnings)

    if len(df_raw) > settings.max_upload_rows:
        warnings.append(f"Row count truncated from {len(df_raw)} to {settings.max_upload_rows} rows.")
        df_raw = df_raw.head(settings.max_upload_rows)

    originals, cleaned_names = deduplicate_headers(list(df_raw.columns))
    cleaned_data: Dict[str, pd.Series] = {}
    column_metas: List[ColumnMeta] = []

    for idx, (orig, clean_name) in enumerate(zip(originals, cleaned_names)):
        cleaned_series, meta = _clean_and_infer_column(df_raw.iloc[:, idx], clean_name, orig)
        cleaned_data[clean_name] = cleaned_series
        column_metas.append(meta)

    clean_df = pd.DataFrame(cleaned_data)
    t_cleaned = time.perf_counter()
    duplicate_rows = int(clean_df.duplicated().sum())
    if duplicate_rows > 0:
        warnings.append(f"Detected {duplicate_rows} duplicate row(s).")

    dataset_id = str(uuid.uuid4())
    table_name = f"dataset_{dataset_id.replace('-', '')}"

    # Build SQLAlchemy table and bulk-load (fast PostgreSQL COPY FROM STDIN; SQLAlchemy fallback for SQLite)
    engine = get_write_engine()
    metadata = MetaData()
    sa_cols = [SAColumn(m.name, _sa_type_for(m.inferred_type), nullable=True) for m in column_metas]
    table = Table(table_name, metadata, *sa_cols)
    metadata.create_all(engine, tables=[table])

    if engine.dialect.name == "postgresql":
        csv_buf = StringIO()
        clean_df.to_csv(csv_buf, index=False, header=False, na_rep="")
        csv_buf.seek(0)
        col_list = ", ".join(f'"{m.name}"' for m in column_metas)
        copy_sql = f'COPY "{table_name}" ({col_list}) FROM STDIN WITH (FORMAT CSV, NULL \'\')'
        t_copy_start = time.perf_counter()
        raw_conn = engine.raw_connection()
        try:
            with raw_conn.cursor() as cur:
                cur.copy_expert(copy_sql, csv_buf, size=65536)
                # Ensure dedicated read-only role can SELECT newly created tables
                # (needed on Supabase where ALTER DEFAULT PRIVILEGES FOR ROLE is restricted).
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'analyst_readonly'")
                if cur.fetchone():
                    cur.execute(f'GRANT SELECT ON TABLE "{table_name}" TO analyst_readonly')
            raw_conn.commit()
        except Exception:
            raw_conn.rollback()
            raise
        finally:
            raw_conn.close()
        logger.info(
            "Ingested %d rows into %s (parse+clean=%.2fs, pg_copy=%.2fs, total=%.2fs)",
            len(clean_df),
            table_name,
            t_cleaned - t_start,
            time.perf_counter() - t_copy_start,
            time.perf_counter() - t_start,
        )
        preview_rows = [
            {k: _serialize_row_value(v) for k, v in rec.items()}
            for rec in clean_df.head(5).to_dict(orient="records")
        ]
    else:
        records: List[Dict[str, Any]] = []
        for row in clean_df.to_dict(orient="records"):
            rec = {}
            for k, v in row.items():
                if v is None or v is pd.NA or v is pd.NaT or (isinstance(v, float) and np.isnan(v)):
                    rec[k] = None
                elif isinstance(v, (np.integer,)):
                    rec[k] = int(v)
                elif isinstance(v, (np.floating,)):
                    rec[k] = float(v)
                elif isinstance(v, (np.bool_,)):
                    rec[k] = bool(v)
                elif isinstance(v, pd.Timestamp):
                    rec[k] = v.to_pydatetime()
                else:
                    rec[k] = v
            records.append(rec)

        batch_size = 500
        with engine.begin() as conn:
            for i in range(0, len(records), batch_size):
                conn.execute(insert(table), records[i : i + batch_size])

        preview_rows = [
            {k: _serialize_row_value(v) for k, v in rec.items()}
            for rec in records[:5]
        ]

    quality_report = DataQualityReport(
        total_rows=len(clean_df),
        total_columns=len(column_metas),
        duplicate_rows=duplicate_rows,
        columns_with_nulls=sum(1 for m in column_metas if m.null_count > 0),
        detected_encoding=encoding,
        sheet_name=chosen_sheet,
        header_row_index=header_idx,
        detected_layout=detected_layout,
        is_unstructured=is_unstructured,
        warnings=warnings,
    )

    suggested_questions = _generate_suggested_questions(column_metas)

    return {
        "id": dataset_id,
        "table_name": table_name,
        "original_filename": filename,
        "row_count": len(clean_df),
        "columns": column_metas,
        "quality_report": quality_report,
        "preview_rows": preview_rows,
        "suggested_questions": suggested_questions,
        "available_sheets": available_sheets,
    }
