"""Smart Excel/CSV structure analyzer: header scoring, unstructured detection,
multi-block splitting, horizontal table transposition, and key-value extraction.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


def _is_blank(val: Any) -> bool:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return True
    return str(val).strip() == ""


def _looks_numeric(val: str) -> bool:
    cleaned = re.sub(r"[₹$€£¥,%\s*()\*]", "", val.strip())
    if not cleaned:
        return False
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def _clean_label(val: str) -> str:
    text = str(val).strip()
    text = re.sub(r"\s*=\s*$", "", text)
    text = re.sub(r"^\s*[+\-∂]\s*", "", text)
    return text.strip()


def detect_header_row_smart(raw_df: pd.DataFrame) -> int:
    """Score the first 15 rows to locate the true header row (skips titles & notes)."""
    max_scan = min(15, len(raw_df))
    best_idx = 0
    best_score = -1.0

    for i in range(max_scan):
        row_vals = [str(v).strip() for v in raw_df.iloc[i].tolist()]
        non_empty = [v for v in row_vals if v != ""]
        if len(non_empty) == 0:
            continue

        fill_ratio = len(non_empty) / max(len(row_vals), 1)
        unique_ratio = len(set(v.lower() for v in non_empty)) / len(non_empty)
        alpha_ratio = sum(1 for v in non_empty if re.search(r"[a-zA-Z]", v)) / len(non_empty)
        short_ratio = sum(1 for v in non_empty if len(v) <= 32) / len(non_empty)
        # Penalize rows that look like a single wide title or long instruction sentence
        single_title_penalty = -1.5 if len(non_empty) == 1 and len(non_empty[0]) > 20 else 0.0
        long_note_penalty = -0.8 if any(len(v) > 60 for v in non_empty) else 0.0

        # Bonus if the next 1-3 rows contain numeric/data values
        data_below_bonus = 0.0
        for j in range(i + 1, min(i + 4, len(raw_df))):
            next_non_empty = [str(v).strip() for v in raw_df.iloc[j].tolist() if not _is_blank(v)]
            if next_non_empty:
                num_ratio = sum(1 for v in next_non_empty if _looks_numeric(v)) / len(next_non_empty)
                if num_ratio >= 0.25:
                    data_below_bonus += 0.6
                break

        score = (
            fill_ratio * 2.2
            + unique_ratio * 1.2
            + alpha_ratio * 1.0
            + short_ratio * 0.8
            + data_below_bonus
            + single_title_penalty
            + long_note_penalty
        )
        if score > best_score:
            best_score = score
            best_idx = i

    return best_idx


def _split_row_ranges(raw_df: pd.DataFrame) -> List[Tuple[int, int]]:
    """Split a sheet into contiguous non-empty row ranges separated by blank rows."""
    ranges: List[Tuple[int, int]] = []
    start: Optional[int] = None

    for i in range(len(raw_df)):
        row_non_empty = any(not _is_blank(v) for v in raw_df.iloc[i].tolist())
        if row_non_empty and start is None:
            start = i
        elif not row_non_empty and start is not None:
            ranges.append((start, i - 1))
            start = None
    if start is not None:
        ranges.append((start, len(raw_df) - 1))
    return ranges


def _block_title(block_df: pd.DataFrame, start_row: int) -> str:
    first_non_empty = [str(v).strip() for v in block_df.iloc[0].tolist() if not _is_blank(v)]
    if first_non_empty:
        return first_non_empty[0][:48]
    return f"Section rows {start_row + 1}"


def _classify_and_transform_block(
    block_df: pd.DataFrame,
    start_row: int,
    end_row: int,
    idx: int,
) -> Optional[Dict[str, Any]]:
    # Drop fully empty columns within this block
    keep_cols = [c for c in block_df.columns if any(not _is_blank(v) for v in block_df[c].tolist())]
    if not keep_cols:
        return None
    sub = block_df[keep_cols].reset_index(drop=True)
    title = _block_title(sub, start_row)

    # Check if block is a horizontal (row-oriented) table:
    # - left column has mostly unique text labels
    # - remaining columns (>= 3) are mostly numeric values
    if sub.shape[0] >= 2 and sub.shape[1] >= 4:
        body = sub.iloc[1:] if len([v for v in sub.iloc[0].tolist() if not _is_blank(v)]) == 1 else sub
        left_vals = [str(v).strip() for v in body.iloc[:, 0].tolist() if not _is_blank(v)]
        right_cells = [
            str(v).strip()
            for r in range(len(body))
            for v in body.iloc[r, 1:].tolist()
            if not _is_blank(v)
        ]
        if left_vals and right_cells:
            left_alpha = sum(1 for v in left_vals if re.search(r"[a-zA-Z]", v)) / len(left_vals)
            left_unique = len(set(v.lower() for v in left_vals)) / len(left_vals)
            right_num = sum(1 for v in right_cells if _looks_numeric(v)) / len(right_cells)
            if left_alpha >= 0.8 and left_unique >= 0.75 and right_num >= 0.65:
                # Transpose row-oriented block into a clean vertical SQL table
                row_labels = [_clean_label(v) or f"metric_{i+1}" for i, v in enumerate(body.iloc[:, 0].tolist())]
                # Keep only rows that have a label
                valid_rows = [i for i, lbl in enumerate(row_labels) if lbl]
                transposed_data: Dict[str, List[Any]] = {}
                period_cols = list(body.columns[1:])
                transposed_data["period"] = [str(i) for i in range(len(period_cols))]
                seen_lbls: Dict[str, int] = {}
                for r_i in valid_rows:
                    base = row_labels[r_i]
                    cnt = seen_lbls.get(base.lower(), 0)
                    seen_lbls[base.lower()] = cnt + 1
                    col_label = base if cnt == 0 else f"{base}_{cnt+1}"
                    transposed_data[col_label] = [
                        re.sub(r"\*$", "", str(v).strip()) if not _is_blank(v) else None
                        for v in body.iloc[r_i, 1:].tolist()
                    ]
                t_df = pd.DataFrame(transposed_data)
                return {
                    "id": f"block_{idx}",
                    "title": title,
                    "kind": "horizontal_transposed",
                    "row_range": f"{start_row + 1}-{end_row + 1}",
                    "rows": len(t_df),
                    "columns": len(t_df.columns),
                    "dataframe": t_df,
                }

    # Avoid misclassifying a normal 2-column vertical table (e.g. City | Sales) as key-value:
    # if row 0 is all text headers and row 1+ has numbers in the second column, keep it vertical.
    row0_vals = [str(v).strip() for v in sub.iloc[0].tolist() if not _is_blank(v)]
    looks_like_vertical_header = (
        len(row0_vals) >= 2
        and all(not _looks_numeric(v) for v in row0_vals)
        and sub.shape[0] >= 2
        and any(_looks_numeric(str(v).strip()) for v in sub.iloc[1:, 1:].values.ravel() if not _is_blank(v))
    )

    # Check if block is a key-value box (e.g. Initial Investment, NPV/IRR/ROC)
    kv_rows: List[Dict[str, Any]] = []
    if not looks_like_vertical_header:
        current_section = title
        for r_i in range(len(sub)):
            non_empty = [str(v).strip() for v in sub.iloc[r_i].tolist() if not _is_blank(v)]
            if len(non_empty) == 1 and re.search(r"[a-zA-Z]", non_empty[0]) and len(non_empty[0]) <= 45:
                current_section = _clean_label(non_empty[0])
            elif len(non_empty) >= 2 and len(non_empty) % 2 == 0:
                # Handle 1 or more side-by-side label/value pairs on the same row
                for p in range(0, len(non_empty), 2):
                    k, val = _clean_label(non_empty[p]), re.sub(r"\*$", "", non_empty[p + 1]).strip()
                    if re.search(r"[a-zA-Z]", k) and len(k) <= 55 and val:
                        kv_rows.append({"section": current_section, "metric": k, "value": val})

    if len(kv_rows) >= 2:
        kv_df = pd.DataFrame(kv_rows)
        return {
            "id": f"block_{idx}",
            "title": title,
            "kind": "key_value",
            "row_range": f"{start_row + 1}-{end_row + 1}",
            "rows": len(kv_df),
            "columns": 3,
            "dataframe": kv_df,
        }

    # Standard vertical table fallback
    if sub.shape[0] >= 2 and sub.shape[1] >= 2:
        hdr_idx = detect_header_row_smart(sub)
        v_df = sub.iloc[hdr_idx + 1 :].copy()
        v_df.columns = [
            str(c).strip() if not _is_blank(c) else f"column_{i + 1}"
            for i, c in enumerate(sub.iloc[hdr_idx].tolist())
        ]
        v_df = v_df.reset_index(drop=True)
        return {
            "id": f"block_{idx}",
            "title": title,
            "kind": "vertical",
            "row_range": f"{start_row + 1}-{end_row + 1}",
            "rows": len(v_df),
            "columns": len(v_df.columns),
            "dataframe": v_df,
        }

    return None


def analyze_sheet_structure(raw_df: pd.DataFrame) -> Dict[str, Any]:
    """Inspect a raw sheet and return layout type, warnings, and parsed table blocks."""
    ranges = _split_row_ranges(raw_df)
    blocks: List[Dict[str, Any]] = []
    for idx, (s, e) in enumerate(ranges, 1):
        blk = _classify_and_transform_block(raw_df.iloc[s : e + 1], s, e, idx)
        if blk is not None:
            blocks.append(blk)

    # Also build a combined key-value summary table if multiple key-value boxes exist
    kv_blocks = [b for b in blocks if b["kind"] == "key_value"]
    if len(kv_blocks) >= 2:
        combined_kv = pd.concat([b["dataframe"] for b in kv_blocks], ignore_index=True)
        blocks.insert(
            0,
            {
                "id": "block_all_kv",
                "title": "All key-value metrics (combined)",
                "kind": "key_value",
                "row_range": f"1-{len(raw_df)}",
                "rows": len(combined_kv),
                "columns": 3,
                "dataframe": combined_kv,
            },
        )

    # Detect unstructured / multi-section sheets (like financial model calculators)
    non_vertical = [b for b in blocks if b["kind"] != "vertical"]
    is_unstructured = len(ranges) >= 3 and (len(blocks) >= 2 or len(non_vertical) >= 1)

    warnings: List[str] = []
    if is_unstructured:
        warnings.append(
            f"Unstructured multi-section sheet detected ({len(blocks)} distinct block(s)). "
            "Pick a specific block (transposed horizontal table or key-value lookup) for accurate SQL analysis."
        )

    detected_layout = "unstructured_multi_block" if is_unstructured else (
        blocks[0]["kind"] if blocks else "vertical"
    )
    return {
        "detected_layout": detected_layout,
        "is_unstructured": is_unstructured,
        "warnings": warnings,
        "blocks": blocks,
    }


def serialize_blocks_summary(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "id": b["id"],
            "title": b["title"],
            "kind": b["kind"],
            "row_range": b["row_range"],
            "rows": b["rows"],
            "columns": b["columns"],
        }
        for b in blocks
    ]
