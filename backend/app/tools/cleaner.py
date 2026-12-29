"""Human-in-the-loop dataset cleaning planner and executor.

Security principle: analyze_cleaning_plan() is strictly read-only.
apply_cleaning_plan() requires explicit human confirmation (confirmed=True)
and executes only the approved action IDs.
"""

from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.core.schemas import CleanAction, CleanApplyResponse, CleanPlanResponse, ColumnMeta
from app.db.connection import get_write_engine
from app.tools.ingestion import _clean_and_infer_column, _sa_type_for, _serialize_row_value
from app.tools.sql_executor import execute_readonly_sql


def _load_full_df(table_name: str, max_rows: int = 50000) -> pd.DataFrame:
    df, _pv, _sql = execute_readonly_sql(
        f'SELECT * FROM "{table_name}"', table_name, max_rows=max_rows
    )
    return df


def _build_actions_from_df(df: pd.DataFrame, cols: List[ColumnMeta]) -> Tuple[List[CleanAction], int]:
    actions: List[CleanAction] = []
    dup_count = int(df.duplicated().sum())
    estimated_rows = len(df)

    if dup_count > 0:
        actions.append(
            CleanAction(
                id="drop_duplicates",
                action_type="drop_duplicates",
                column=None,
                description=f"Remove {dup_count} exact duplicate row(s)",
                affected_count=dup_count,
                risk_level="medium",
                selected_by_default=True,
            )
        )
        estimated_rows -= dup_count

    for col in cols:
        if col.name not in df.columns:
            continue
        series = df[col.name]

        if col.inferred_type == "text":
            str_s = series.dropna().astype(str)
            ws_issues = int((str_s != str_s.str.strip()).sum())
            if ws_issues > 0:
                actions.append(
                    CleanAction(
                        id=f"trim:{col.name}",
                        action_type="trim_whitespace",
                        column=col.name,
                        description=f"Trim leading/trailing spaces in '{col.name}' ({ws_issues} cell(s))",
                        affected_count=ws_issues,
                        risk_level="low",
                        selected_by_default=True,
                    )
                )
            nulls = int(series.isna().sum())
            if nulls > 0:
                actions.append(
                    CleanAction(
                        id=f"fill_text:{col.name}",
                        action_type="fill_text_unknown",
                        column=col.name,
                        description=f"Fill {nulls} missing text cell(s) in '{col.name}' with 'Unknown'",
                        affected_count=nulls,
                        risk_level="medium",
                        selected_by_default=False,
                    )
                )

        if col.inferred_type in ("integer", "float", "currency"):
            nulls = int(series.isna().sum())
            if nulls > 0:
                med = pd.to_numeric(series, errors="coerce").median()
                med_label = f"{float(med):,.2f}" if pd.notna(med) else "0"
                actions.append(
                    CleanAction(
                        id=f"fill_median:{col.name}",
                        action_type="fill_numeric_median",
                        column=col.name,
                        description=f"Fill {nulls} missing numeric cell(s) in '{col.name}' with median ({med_label})",
                        affected_count=nulls,
                        risk_level="medium",
                        selected_by_default=False,
                    )
                )

    return actions, max(0, estimated_rows)


def build_cleaning_plan(dataset_id: str, table_name: str, cols: List[ColumnMeta]) -> CleanPlanResponse:
    df = _load_full_df(table_name)
    actions, estimated_rows = _build_actions_from_df(df, cols)
    note = (
        "Preview only. No private data has been modified. Review and approve the exact actions you want to apply."
        if actions
        else "This dataset is already clean — no duplicates, whitespace issues, or missing values detected."
    )
    return CleanPlanResponse(
        dataset_id=dataset_id,
        table_name=table_name,
        original_rows=len(df),
        estimated_rows_after=estimated_rows,
        actions=actions,
        note=note,
    )


def apply_cleaning_plan(
    dataset_id: str,
    table_name: str,
    cols: List[ColumnMeta],
    approved_action_ids: List[str],
    confirmed: bool,
) -> Tuple[CleanApplyResponse, List[Dict[str, Any]], int, int]:
    """Apply ONLY approved actions after explicit human confirmation.

    Returns (response, updated_columns_dump, new_row_count, new_duplicate_count).
    """
    if not confirmed:
        raise ValueError("Explicit human confirmation (confirmed=true) is required before modifying data.")

    df = _load_full_df(table_name)
    rows_before = len(df)
    available_actions, _ = _build_actions_from_df(df, cols)
    action_map = {a.id: a for a in available_actions}

    applied_labels: List[str] = []
    cells_modified = 0
    work_df = df.copy()

    for aid in approved_action_ids:
        action = action_map.get(aid)
        if not action:
            continue

        if action.action_type == "drop_duplicates":
            before = len(work_df)
            work_df = work_df.drop_duplicates().reset_index(drop=True)
            removed = before - len(work_df)
            if removed > 0:
                applied_labels.append(f"Removed {removed} duplicate row(s)")

        elif action.action_type == "trim_whitespace" and action.column in work_df.columns:
            col = action.column
            before_vals = work_df[col].copy()
            work_df[col] = work_df[col].map(lambda v: v.strip() if isinstance(v, str) else v)
            changed = int((before_vals.fillna("") != work_df[col].fillna("")).sum())
            cells_modified += changed
            applied_labels.append(f"Trimmed whitespace in '{col}' ({changed} cell(s))")

        elif action.action_type == "fill_text_unknown" and action.column in work_df.columns:
            col = action.column
            missing = int(work_df[col].isna().sum())
            work_df[col] = work_df[col].fillna("Unknown")
            cells_modified += missing
            applied_labels.append(f"Filled {missing} missing value(s) in '{col}' with 'Unknown'")

        elif action.action_type == "fill_numeric_median" and action.column in work_df.columns:
            col = action.column
            num_s = pd.to_numeric(work_df[col], errors="coerce")
            med = num_s.median()
            if pd.notna(med):
                missing = int(num_s.isna().sum())
                work_df[col] = num_s.fillna(float(med))
                cells_modified += missing
                applied_labels.append(f"Filled {missing} missing value(s) in '{col}' with median ({float(med):,.2f})")

    if not applied_labels:
        raise ValueError("None of the selected cleaning actions were applicable to this dataset.")

    # Re-profile columns and atomically replace table contents via write role
    new_cols: List[ColumnMeta] = []
    for meta in cols:
        if meta.name not in work_df.columns:
            continue
        _cleaned, updated_meta = _clean_and_infer_column(work_df[meta.name], meta.name, meta.original_name)
        new_cols.append(updated_meta)

    from sqlalchemy import Column as SAColumn, MetaData, Table, insert

    engine = get_write_engine()
    metadata = MetaData()
    sa_cols = [SAColumn(m.name, _sa_type_for(m.inferred_type), nullable=True) for m in new_cols]
    table = Table(table_name, metadata, *sa_cols)

    records: List[Dict[str, Any]] = []
    for row in work_df.to_dict(orient="records"):
        rec = {}
        for k, v in row.items():
            if v is None or v is pd.NA or v is pd.NaT or (isinstance(v, float) and np.isnan(v)):
                rec[k] = None
            else:
                rec[k] = _serialize_row_value(v)
        records.append(rec)

    with engine.begin() as conn:
        conn.execute(text(f'DELETE FROM "{table_name}"'))
        for i in range(0, len(records), 500):
            conn.execute(insert(table), records[i : i + 500])

    new_dups = int(work_df.duplicated().sum())
    resp = CleanApplyResponse(
        dataset_id=dataset_id,
        applied_actions=applied_labels,
        rows_before=rows_before,
        rows_after=len(work_df),
        cells_modified=cells_modified,
        message=f"Applied {len(applied_labels)} approved action(s). Quality profile updated.",
    )
    return resp, [c.model_dump() for c in new_cols], len(work_df), new_dups
