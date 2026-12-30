"""Safe, pre-built analytical tools (summary stats, correlations, anomalies, forecasting).

Replaces unsafe arbitrary exec() with bounded, deterministic statistical functions
backed by read-only SQL queries against the active dataset table.
"""

from typing import Any, Dict, List, Optional, Tuple
import warnings

import numpy as np
import pandas as pd

from app.core.schemas import ColumnMeta, TablePreview
from app.tools.semantics import is_identifier_meta, is_measurable_numeric
from app.tools.sql_executor import dataframe_to_preview, execute_readonly_sql


def _load_bounded_columns(
    table_name: str,
    columns: List[str],
    max_rows: int = 5000,
) -> Tuple[pd.DataFrame, str]:
    col_sql = ", ".join(f'"{c}"' for c in columns)
    query = f'SELECT {col_sql} FROM "{table_name}" LIMIT {int(max_rows)}'
    df, _preview, safe_sql = execute_readonly_sql(query, table_name, max_rows=max_rows)
    return df, safe_sql


def run_summary_stats(
    table_name: str,
    schema_cols: List[ColumnMeta],
    target_column: Optional[str] = None,
) -> Tuple[pd.DataFrame, TablePreview, str, Dict[str, Any]]:
    col_map = {c.name: c for c in schema_cols}
    if target_column and target_column in col_map and is_identifier_meta(col_map[target_column]):
        raise ValueError(
            f"'{target_column}' looks like a unique identifier, not a measurable metric. "
            f"Use COUNT(DISTINCT {target_column}) instead of mean/sum/average."
        )
    numeric_cols = [c.name for c in schema_cols if is_measurable_numeric(c)]
    if target_column and target_column in numeric_cols:
        numeric_cols = [target_column]
    if not numeric_cols:
        raise ValueError("No measurable numeric columns found (identifier columns like IDs are excluded).")

    df, safe_sql = _load_bounded_columns(table_name, numeric_cols)
    rows: List[Dict[str, Any]] = []
    for col in numeric_cols:
        s = pd.to_numeric(df[col], errors="coerce").dropna()
        if s.empty:
            continue
        rows.append(
            {
                "column": col,
                "count": int(s.count()),
                "nulls": int(df[col].isna().sum()),
                "mean": round(float(s.mean()), 4),
                "std": round(float(s.std()), 4) if len(s) > 1 else 0.0,
                "min": round(float(s.min()), 4),
                "p25": round(float(s.quantile(0.25)), 4),
                "median": round(float(s.median()), 4),
                "p75": round(float(s.quantile(0.75)), 4),
                "max": round(float(s.max()), 4),
            }
        )
    out_df = pd.DataFrame(rows)
    code_desc = f"-- Analytics tool: summary_stats({numeric_cols})\n{safe_sql}"
    return out_df, dataframe_to_preview(out_df), code_desc, {"tool": "summary_stats", "columns": numeric_cols}


def run_correlation_matrix(
    table_name: str,
    schema_cols: List[ColumnMeta],
    columns: Optional[List[str]] = None,
) -> Tuple[pd.DataFrame, TablePreview, str, Dict[str, Any]]:
    all_numeric = [c.name for c in schema_cols if is_measurable_numeric(c)]
    selected = [c for c in (columns or all_numeric) if c in all_numeric]
    if len(selected) < 2:
        raise ValueError("Need at least two measurable numeric columns (IDs excluded) to compute correlations.")

    df, safe_sql = _load_bounded_columns(table_name, selected)
    num_df = df.apply(pd.to_numeric, errors="coerce")
    corr = num_df.corr(method="pearson").round(4)

    pairs: List[Dict[str, Any]] = []
    cols_list = list(corr.columns)
    for i in range(len(cols_list)):
        for j in range(i + 1, len(cols_list)):
            val = corr.iloc[i, j]
            if pd.notna(val):
                pairs.append(
                    {
                        "column_a": cols_list[i],
                        "column_b": cols_list[j],
                        "pearson_r": round(float(val), 4),
                        "abs_r": round(abs(float(val)), 4),
                    }
                )
    pairs.sort(key=lambda r: r["abs_r"], reverse=True)
    out_df = pd.DataFrame(pairs)
    code_desc = f"-- Analytics tool: correlation_matrix({selected})\n{safe_sql}"
    return out_df, dataframe_to_preview(out_df), code_desc, {"tool": "correlation_matrix", "top_pairs": pairs[:5]}


def run_detect_anomalies(
    table_name: str,
    schema_cols: List[ColumnMeta],
    target_column: Optional[str] = None,
    label_column: Optional[str] = None,
) -> Tuple[pd.DataFrame, TablePreview, str, Dict[str, Any]]:
    col_map = {c.name: c for c in schema_cols}
    if target_column and target_column in col_map and is_identifier_meta(col_map[target_column]):
        raise ValueError(
            f"'{target_column}' is an identifier column, so outlier detection isn't meaningful on it."
        )
    numeric_cols = [c.name for c in schema_cols if is_measurable_numeric(c)]
    if not numeric_cols:
        raise ValueError("No measurable numeric columns available for outlier detection (IDs excluded).")

    col = target_column if (target_column in numeric_cols) else numeric_cols[0]
    all_names = [c.name for c in schema_cols]
    cols_to_fetch = [col]
    if label_column and label_column in all_names and label_column != col:
        cols_to_fetch.insert(0, label_column)
    else:
        # Grab first text or date column for context
        ctx = next((c.name for c in schema_cols if c.inferred_type in ("text", "date", "datetime") and c.name != col), None)
        if ctx:
            cols_to_fetch.insert(0, ctx)

    df, safe_sql = _load_bounded_columns(table_name, cols_to_fetch)
    s = pd.to_numeric(df[col], errors="coerce")
    valid = s.dropna()
    if len(valid) < 4:
        raise ValueError(f"Not enough numeric values in '{col}' to detect outliers.")

    q1 = float(valid.quantile(0.25))
    q3 = float(valid.quantile(0.75))
    iqr = q3 - q1
    lower = q1 - 1.5 * iqr
    upper = q3 + 1.5 * iqr

    mean = float(valid.mean())
    std = float(valid.std()) or 1.0

    df["_value_num"] = s
    df["z_score"] = ((s - mean) / std).round(2)
    mask = (s < lower) | (s > upper)
    outliers = df[mask].copy()
    outliers["direction"] = np.where(outliers["_value_num"] > upper, "high", "low")
    outliers = outliers.drop(columns=["_value_num"]).sort_values(by="z_score", key=lambda x: x.abs(), ascending=False)

    summary = {
        "tool": "detect_anomalies",
        "column": col,
        "total_checked": int(len(valid)),
        "outlier_count": int(len(outliers)),
        "iqr_lower": round(lower, 4),
        "iqr_upper": round(upper, 4),
    }
    code_desc = f"-- Analytics tool: detect_anomalies(column='{col}', method='IQR 1.5x')\n{safe_sql}"
    return outliers.head(50), dataframe_to_preview(outliers.head(50)), code_desc, summary


def run_forecast_timeseries(
    table_name: str,
    schema_cols: List[ColumnMeta],
    date_column: Optional[str] = None,
    value_column: Optional[str] = None,
    periods: int = 3,
    freq: str = "M",
) -> Tuple[pd.DataFrame, TablePreview, str, Dict[str, Any]]:
    date_cols = [c.name for c in schema_cols if c.inferred_type in ("date", "datetime")]
    # Allow already-uploaded date-like text columns (e.g. order_date='1/15/2011') to be parsed on the fly
    if not date_cols and date_column and any(c.name == date_column for c in schema_cols):
        date_cols = [date_column]
    if not date_cols:
        hinted = [
            c.name for c in schema_cols
            if c.inferred_type == "text" and any(k in c.name.lower() for k in ("date", "time", "month", "year"))
        ]
        if hinted:
            date_cols = hinted
    num_cols = [c.name for c in schema_cols if is_measurable_numeric(c)]

    if not date_cols:
        raise ValueError("No date/datetime column found for forecasting.")
    if not num_cols:
        raise ValueError("No measurable numeric column found for forecasting (IDs excluded).")

    d_col = date_column if (date_column and any(c.name == date_column for c in schema_cols)) else date_cols[0]
    v_col = value_column if value_column in num_cols else num_cols[0]
    periods = max(1, min(int(periods), 12))

    df, safe_sql = _load_bounded_columns(table_name, [d_col, v_col])
    raw_dates = df[d_col]
    if pd.api.types.is_datetime64_any_dtype(raw_dates):
        df[d_col] = raw_dates
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            p_dmy = pd.to_datetime(raw_dates, errors="coerce", dayfirst=True)
            p_mdy = pd.to_datetime(raw_dates, errors="coerce", dayfirst=False)
        df[d_col] = p_mdy if p_mdy.notna().mean() > p_dmy.notna().mean() else p_dmy
    df[v_col] = pd.to_numeric(df[v_col], errors="coerce")
    df = df.dropna(subset=[d_col, v_col])

    if len(df) < 3:
        raise ValueError("Need at least 3 dated records to build a forecast.")

    freq_map = {"D": "D", "W": "W", "M": "MS", "Q": "QS"}
    pd_freq = freq_map.get(freq.upper(), "MS")
    grouped = df.set_index(d_col)[v_col].resample(pd_freq).sum().reset_index()
    grouped = grouped[grouped[v_col] != 0].reset_index(drop=True)

    if len(grouped) < 2:
        # Fall back to daily aggregation if monthly collapses to 1 point
        pd_freq = "D"
        grouped = df.set_index(d_col)[v_col].resample(pd_freq).sum().reset_index()
        grouped = grouped[grouped[v_col] != 0].reset_index(drop=True)

    if len(grouped) < 2:
        raise ValueError("Need at least 2 distinct time periods to build a forecast.")

    x = np.arange(len(grouped), dtype=float)
    y = grouped[v_col].astype(float).values
    slope, intercept = np.polyfit(x, y, 1)
    y_pred = slope * x + intercept
    ss_res = float(np.sum((y - y_pred) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = round(1.0 - (ss_res / ss_tot), 4) if ss_tot > 0 else 0.0

    last_date = grouped[d_col].iloc[-1]
    future_dates = pd.date_range(start=last_date, periods=periods + 1, freq=pd_freq)[1:]
    future_x = np.arange(len(grouped), len(grouped) + periods, dtype=float)
    future_y = np.maximum(0.0, slope * future_x + intercept)

    hist_out = pd.DataFrame(
        {
            "period": grouped[d_col].dt.strftime("%Y-%m-%d"),
            "value": np.round(y, 2),
            "series": "actual",
        }
    )
    fut_out = pd.DataFrame(
        {
            "period": future_dates.strftime("%Y-%m-%d"),
            "value": np.round(future_y, 2),
            "series": "forecast",
        }
    )
    out_df = pd.concat([hist_out, fut_out], ignore_index=True)

    summary = {
        "tool": "forecast_timeseries",
        "date_column": d_col,
        "value_column": v_col,
        "frequency": pd_freq,
        "periods_ahead": periods,
        "slope_per_period": round(float(slope), 2),
        "r2_fit": r2,
        "forecasts": fut_out.to_dict(orient="records"),
    }
    code_desc = (
        f"-- Analytics tool: forecast_timeseries(date='{d_col}', value='{v_col}', "
        f"periods={periods}, freq='{pd_freq}', linear_trend_r2={r2})\n{safe_sql}"
    )
    return out_df, dataframe_to_preview(out_df), code_desc, summary


def dispatch_analytics_tool(
    tool_name: str,
    table_name: str,
    schema_cols: List[ColumnMeta],
    params: Dict[str, Any],
) -> Tuple[pd.DataFrame, TablePreview, str, Dict[str, Any]]:
    if tool_name == "summary_stats":
        return run_summary_stats(table_name, schema_cols, target_column=params.get("column"))
    if tool_name == "correlation_matrix":
        return run_correlation_matrix(table_name, schema_cols, columns=params.get("columns"))
    if tool_name == "detect_anomalies":
        return run_detect_anomalies(
            table_name,
            schema_cols,
            target_column=params.get("column"),
            label_column=params.get("label_column"),
        )
    if tool_name == "forecast_timeseries":
        return run_forecast_timeseries(
            table_name,
            schema_cols,
            date_column=params.get("date_column"),
            value_column=params.get("value_column"),
            periods=int(params.get("periods", 3)),
            freq=str(params.get("freq", "M")),
        )
    raise ValueError(f"Unknown analytics tool: '{tool_name}'.")
