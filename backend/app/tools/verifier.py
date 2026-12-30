"""Automated number-verification gate to confirm AI answers match real tool outputs."""

import math
import re
from typing import Any, Dict, List, Optional, Set

from app.core.schemas import TablePreview

# Matches formatted numbers like 47,927.65, 23.55%, 583436.72, 0.2355
_NUM_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+\.\d+|-?\d{2,})%?")


def _flatten_numbers(obj: Any, pool: Set[float]) -> None:
    if obj is None or isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        if math.isfinite(obj):
            pool.add(float(obj))
            # Allow percentages represented as decimals (e.g. 0.2355 <-> 23.55%)
            if 0 < abs(obj) <= 2:
                pool.add(float(obj) * 100.0)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _flatten_numbers(v, pool)
    elif isinstance(obj, list):
        for item in obj:
            _flatten_numbers(item, pool)
    elif isinstance(obj, str):
        for m in _NUM_PATTERN.finditer(obj):
            try:
                val = float(m.group(1).replace(",", ""))
                pool.add(val)
                if 0 < abs(val) <= 2:
                    pool.add(val * 100.0)
            except ValueError:
                pass


def _matches_pool(candidate: float, pool: Set[float]) -> bool:
    for ref in pool:
        if ref == 0 and candidate == 0:
            return True
        diff = abs(candidate - ref)
        tol = max(0.05, abs(ref) * 0.015)  # 1.5% tolerance covers rounding (e.g., 47,928 vs 47,927.65)
        if diff <= tol:
            return True
    return False


_ERROR_REFUSAL_PATTERN = re.compile(
    r"(insufficient privileges|permission denied|permission restrictions|"
    r"unable to access the database|database access error|failed after \d+ retries)",
    re.IGNORECASE,
)


def is_error_refusal_text(text: str) -> bool:
    return bool(text and _ERROR_REFUSAL_PATTERN.search(text))


def verify_answer_numbers(
    answer: str,
    preview: Optional[TablePreview],
    analytics_summary: Optional[Dict[str, Any]] = None,
    *,
    row_count: int = 0,
    retries: int = 0,
    user_message: str = "",
) -> Dict[str, Any]:
    """Cross-check significant numeric claims in `answer` against executed tool output."""
    if is_error_refusal_text(answer):
        return {
            "verified": False,
            "confidence": "check",
            "unverified_numbers": [],
            "verification_note": "Answer reports a database/permission error — not verified.",
        }

    if not answer or (preview is None and analytics_summary is None):
        return {
            "verified": True,
            "confidence": "high",
            "unverified_numbers": [],
            "verification_note": None,
        }

    pool: Set[float] = set()
    if row_count:
        pool.add(float(row_count))
    if preview:
        _flatten_numbers(preview.rows, pool)
        pool.add(float(preview.returned_rows))
    if analytics_summary:
        _flatten_numbers(analytics_summary, pool)
    # Numbers explicitly typed by the user (e.g. "top 5", "2030") are allowed in the reply
    _flatten_numbers(user_message, pool)

    unverified: List[str] = []
    for match in _NUM_PATTERN.finditer(answer):
        raw_tok = match.group(0)
        num_str = match.group(1).replace(",", "")
        try:
            val = float(num_str)
        except ValueError:
            continue
        # Skip tiny integers (e.g., "10" in "top 10", list indices) unless decimal or percentage
        if "." not in num_str and "%" not in raw_tok and abs(val) < 15:
            continue
        # Skip 4-digit calendar years (1900..2100) unless clearly currency/decimal
        if "." not in num_str and "," not in match.group(1) and 1900 <= val <= 2100:
            continue
        if not _matches_pool(val, pool):
            if raw_tok not in unverified:
                unverified.append(raw_tok)

    if unverified:
        return {
            "verified": False,
            "confidence": "check",
            "unverified_numbers": unverified[:5],
            "verification_note": f"Could not auto-match {', '.join(unverified[:3])} in returned rows — review SQL.",
        }

    if (preview and preview.truncated) or retries > 0:
        reason = "Result truncated at row cap." if (preview and preview.truncated) else f"Succeeded after {retries} retry."
        return {
            "verified": True,
            "confidence": "medium",
            "unverified_numbers": [],
            "verification_note": reason,
        }

    return {
        "verified": True,
        "confidence": "high",
        "unverified_numbers": [],
        "verification_note": "Numbers verified against executed query output.",
    }
