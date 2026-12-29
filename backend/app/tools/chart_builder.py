"""Deterministic Plotly JSON builder from a lightweight ChartSpec + real DataFrame."""

import json
import re
from typing import Any, Dict, Optional

import pandas as pd
import plotly.graph_objects as go

from app.core.schemas import ChartSpec

_EXPLICIT_CHART_WORDS = re.compile(
    r"\b(plot|chart|graph|visuali[sz]e|draw|bar|line|pie|scatter|histogram|trend|distribution|over time)\b",
    re.IGNORECASE,
)
_LOOKUP_INTENT = re.compile(
    r"^\s*(what is|what's|whats|find|get|give me the value|tell me|show the value|how much is|how many)\b",
    re.IGNORECASE,
)


def should_render_chart(
    df: pd.DataFrame,
    spec: Optional[ChartSpec],
    *,
    user_message: str = "",
    detected_layout: str = "vertical",
) -> bool:
    """Gate chart creation so point lookups and mixed-unit scales stay clean table-only answers."""
    if df is None or df.empty or spec is None or not spec.should_chart or not spec.chart_type:
        return False

    explicit_chart = bool(_EXPLICIT_CHART_WORDS.search(user_message or ""))
    row_count = len(df)

    # Rule 1: key-value lookup sheets mix units ($, %, years) -> skip chart unless asked
    if detected_layout == "key_value" and not explicit_chart:
        return False

    # Rule 2: skip tiny lookup tables (<= 2 rows) unless explicitly asked to plot
    if row_count < 3 and not explicit_chart:
        return False

    # Rule 3: simple "what is ..." lookup questions with <= 4 rows stay clean text + table
    if _LOOKUP_INTENT.search(user_message or "") and row_count <= 4 and not explicit_chart:
        return False

    # Rule 4: block extreme scale mismatch on small bar/pie charts (e.g. NPV 47,927 vs IRR 0.2355)
    if spec.chart_type in ("bar", "pie") and row_count <= 4:
        y_col = _resolve_col(df, spec.y_col)
        if y_col:
            vals = pd.to_numeric(df[y_col], errors="coerce").dropna().abs()
            pos = vals[vals > 0]
            if len(pos) >= 2 and (float(pos.max()) / float(pos.min())) > 100.0:
                return False

    return True


def _resolve_col(df: pd.DataFrame, name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    if name in df.columns:
        return name
    lower_map = {str(c).lower(): c for c in df.columns}
    return lower_map.get(str(name).lower())


def _auto_infer_spec(df: pd.DataFrame) -> Optional[ChartSpec]:
    if df.empty or len(df) < 2 or len(df.columns) < 2:
        return None
    cols = list(df.columns)
    num_cols = [c for c in cols if pd.api.types.is_numeric_dtype(df[c])]
    if not num_cols:
        return None
    non_num = [c for c in cols if c not in num_cols]
    x_col = non_num[0] if non_num else cols[0]
    y_col = num_cols[0] if num_cols[0] != x_col else (num_cols[1] if len(num_cols) > 1 else None)
    if not y_col:
        return None
    is_time = any(k in str(x_col).lower() for k in ("date", "month", "year", "period", "week", "day"))
    return ChartSpec(
        should_chart=True,
        chart_type="line" if is_time else "bar",
        x_col=str(x_col),
        y_col=str(y_col),
        title=f"{y_col} by {x_col}",
    )


def build_plotly_json(df: pd.DataFrame, spec: Optional[ChartSpec]) -> Optional[Dict[str, Any]]:
    """Convert a DataFrame + ChartSpec into serialized Plotly JSON dict (no hallucinated data)."""
    if df is None or df.empty:
        return None

    active_spec = spec if (spec and spec.should_chart and spec.chart_type) else None
    if active_spec is None:
        return None

    plot_df = df.head(200).copy()
    chart_type = active_spec.chart_type
    x_col = _resolve_col(plot_df, active_spec.x_col)
    y_col = _resolve_col(plot_df, active_spec.y_col)
    color_col = _resolve_col(plot_df, active_spec.color_col)

    if chart_type == "histogram":
        target = y_col or x_col
        if not target:
            return None
        fig = go.Figure(
            data=[
                go.Histogram(
                    x=plot_df[target].tolist(),
                    marker_color="#6366f1",
                    opacity=0.85,
                )
            ]
        )
    elif chart_type == "pie":
        if not x_col or not y_col:
            return None
        fig = go.Figure(
            data=[
                go.Pie(
                    labels=plot_df[x_col].astype(str).tolist(),
                    values=pd.to_numeric(plot_df[y_col], errors="coerce").fillna(0).tolist(),
                    hole=0.38,
                )
            ]
        )
    elif color_col and x_col and y_col:
        fig = go.Figure()
        for group_name, grp in plot_df.groupby(color_col):
            if chart_type == "line":
                fig.add_trace(
                    go.Scatter(
                        x=grp[x_col].astype(str).tolist(),
                        y=pd.to_numeric(grp[y_col], errors="coerce").tolist(),
                        mode="lines+markers",
                        name=str(group_name),
                    )
                )
            elif chart_type == "scatter":
                fig.add_trace(
                    go.Scatter(
                        x=pd.to_numeric(grp[x_col], errors="coerce").tolist()
                        if pd.api.types.is_numeric_dtype(grp[x_col])
                        else grp[x_col].astype(str).tolist(),
                        y=pd.to_numeric(grp[y_col], errors="coerce").tolist(),
                        mode="markers",
                        name=str(group_name),
                    )
                )
            else:
                fig.add_trace(
                    go.Bar(
                        x=grp[x_col].astype(str).tolist(),
                        y=pd.to_numeric(grp[y_col], errors="coerce").tolist(),
                        name=str(group_name),
                    )
                )
    else:
        if not x_col or not y_col:
            fallback = _auto_infer_spec(plot_df)
            if not fallback:
                return None
            return build_plotly_json(plot_df, fallback)

        y_vals = pd.to_numeric(plot_df[y_col], errors="coerce").tolist()
        if chart_type == "line":
            fig = go.Figure(
                data=[
                    go.Scatter(
                        x=plot_df[x_col].astype(str).tolist(),
                        y=y_vals,
                        mode="lines+markers",
                        line=dict(color="#6366f1", width=2.5),
                    )
                ]
            )
        elif chart_type == "scatter":
            x_vals = (
                pd.to_numeric(plot_df[x_col], errors="coerce").tolist()
                if pd.api.types.is_numeric_dtype(plot_df[x_col])
                else plot_df[x_col].astype(str).tolist()
            )
            fig = go.Figure(
                data=[
                    go.Scatter(
                        x=x_vals,
                        y=y_vals,
                        mode="markers",
                        marker=dict(color="#6366f1", size=9, opacity=0.8),
                    )
                ]
            )
        else:
            fig = go.Figure(
                data=[
                    go.Bar(
                        x=plot_df[x_col].astype(str).tolist(),
                        y=y_vals,
                        marker_color="#6366f1",
                    )
                ]
            )

    fig.update_layout(
        title=dict(text=active_spec.title or f"{y_col or ''} vs {x_col or ''}".strip(" vs"), font=dict(size=15)),
        xaxis_title=active_spec.x_label or (str(x_col) if x_col else ""),
        yaxis_title=active_spec.y_label or (str(y_col) if y_col else ""),
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(15,23,42,0.35)",
        margin=dict(l=48, r=24, t=48, b=48),
        height=340,
        font=dict(family="Inter, system-ui, sans-serif", size=12, color="#e2e8f0"),
    )

    return json.loads(fig.to_json())
