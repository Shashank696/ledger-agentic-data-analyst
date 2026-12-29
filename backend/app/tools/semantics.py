"""Shared semantic helpers for distinguishing unique identifiers from measurable metrics."""

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.schemas import ColumnMeta

# Token-level identifier names (avoids false positives like "paid", "valid", "width", "liquidity")
ID_EXACT_TOKENS = {
    "id", "ids", "uuid", "guid", "sku", "ssn", "sin", "pan", "gstin",
    "aadhaar", "aadhar", "zip", "zipcode", "pin", "pincode", "postal",
    "postcode", "phone", "mobile", "tel", "telephone", "fax", "cell",
    "serial", "iban", "swift", "routing", "isbn", "ean", "upc", "hash",
    "token", "key", "pk", "fk", "idx", "seq", "ssn_no",
}

ID_NAME_PATTERNS = re.compile(
    r"(^|_)("
    r"id|uuid|guid|sku|ssn|pan|aadhaar|aadhar|zip|zipcode|pin|pincode|"
    r"postal|postcode|phone|mobile|telephone|fax|serial|iban|isbn|"
    r"account_no|invoice_no|receipt_no|order_no|emp_no|employee_no|"
    r"user_no|cust_no|ref_no|ticket_no|tracking_no|license_no|reg_no|"
    r"phone_no|mobile_no|zip_code|postal_code|pin_code|emp_code|"
    r"employee_code|user_code|order_code|customer_code|product_code|"
    r"row_num|record_num|seq_num|sl_no|sr_no|index_col"
    r")($|_)",
    re.IGNORECASE,
)

SOFT_ID_TOKENS = {"no", "num", "number", "code", "ref", "index", "rank"}


def is_identifier_column_name(name: str) -> bool:
    """Return True if a cleaned column name strongly indicates an identifier."""
    low = (name or "").strip().lower()
    if not low:
        return False
    if low in ID_EXACT_TOKENS:
        return True
    if ID_NAME_PATTERNS.search(low):
        return True
    tokens = set(re.split(r"[_\-\s]+", low))
    return bool(tokens & ID_EXACT_TOKENS)


def detect_is_identifier(
    name: str,
    inferred_type: str,
    unique_count: int,
    non_null_count: int,
    sample_values: list | None = None,
    min_value=None,
    max_value=None,
) -> bool:
    """Combine column-name semantics, uniqueness ratio, and value fingerprinting."""
    if inferred_type in ("date", "datetime", "boolean"):
        return False
    if is_identifier_column_name(name):
        return True
    if inferred_type == "integer" and non_null_count >= 20:
        tokens = set(re.split(r"[_\-\s]+", (name or "").strip().lower()))
        uniqueness_ratio = unique_count / max(non_null_count, 1)
        if (tokens & SOFT_ID_TOKENS) and uniqueness_ratio >= 0.95:
            return True
        # Value fingerprint 1: strict sequential integers (e.g. 1..N or 1001..1000+N)
        if (
            unique_count == non_null_count
            and isinstance(min_value, (int, float))
            and isinstance(max_value, (int, float))
            and (max_value - min_value + 1) == non_null_count
        ):
            return True
        # Value fingerprint 2: fixed-length 6+ digit codes (e.g. PIN/ZIP/phone) with high uniqueness
        if sample_values and len(sample_values) >= 3 and uniqueness_ratio >= 0.5:
            lengths = {len(str(int(v))) for v in sample_values if isinstance(v, (int, float)) and v >= 0}
            if len(lengths) == 1 and next(iter(lengths)) in (6, 10, 12):
                return True
    return False


def is_identifier_meta(col: "ColumnMeta") -> bool:
    """Evaluate identifier status for both newly ingested and legacy metadata records."""
    if getattr(col, "is_identifier", False):
        return True
    return is_identifier_column_name(col.name) or is_identifier_column_name(col.original_name)


def is_measurable_numeric(col: "ColumnMeta") -> bool:
    """Return True only if column is numeric/currency AND NOT an identifier."""
    return col.inferred_type in ("integer", "float", "currency") and not is_identifier_meta(col)
