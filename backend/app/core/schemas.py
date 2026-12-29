"""Pydantic contracts for API payloads, schema metadata, and agent outputs."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class ColumnMeta(BaseModel):
    name: str
    original_name: str
    inferred_type: Literal["integer", "float", "currency", "boolean", "date", "datetime", "text"]
    sql_type: str
    nullable: bool = True
    null_count: int = 0
    null_pct: float = 0.0
    unique_count: int = 0
    sample_values: List[Any] = Field(default_factory=list)
    top_values: List[Any] = Field(default_factory=list)
    currency_symbol: Optional[str] = None
    min_value: Optional[Any] = None
    max_value: Optional[Any] = None
    is_identifier: bool = False


class DataQualityReport(BaseModel):
    total_rows: int
    total_columns: int
    duplicate_rows: int
    columns_with_nulls: int
    detected_encoding: str
    sheet_name: Optional[str] = None
    header_row_index: int = 0
    detected_layout: str = "vertical"
    is_unstructured: bool = False
    warnings: List[str] = Field(default_factory=list)


class DatasetResponse(BaseModel):
    id: str
    table_name: str
    original_filename: str
    row_count: int
    columns: List[ColumnMeta]
    quality_report: DataQualityReport
    preview_rows: List[Dict[str, Any]] = Field(default_factory=list)
    suggested_questions: List[str] = Field(default_factory=list)
    available_sheets: List[str] = Field(default_factory=list)
    created_at: datetime


class DatasetSummary(BaseModel):
    id: str
    table_name: str
    original_filename: str
    row_count: int
    column_count: int
    created_at: datetime


class TablePreview(BaseModel):
    columns: List[str]
    rows: List[Dict[str, Any]]
    returned_rows: int
    truncated: bool = False


class ChartSpec(BaseModel):
    should_chart: bool = False
    chart_type: Optional[Literal["bar", "line", "scatter", "pie", "histogram"]] = None
    x_col: Optional[str] = None
    y_col: Optional[str] = None
    color_col: Optional[str] = None
    title: Optional[str] = None
    x_label: Optional[str] = None
    y_label: Optional[str] = None


class PlanDecision(BaseModel):
    route: Literal["sql", "analytics", "direct"]
    reasoning: str
    sql_query: Optional[str] = None
    analytics_tool: Optional[
        Literal["summary_stats", "correlation_matrix", "detect_anomalies", "forecast_timeseries"]
    ] = None
    analytics_params: Dict[str, Any] = Field(default_factory=dict)
    direct_answer: Optional[str] = None


class ChatRequest(BaseModel):
    dataset_id: str
    session_id: Optional[str] = None
    message: str = Field(..., min_length=1, max_length=2000)


class ChatResponse(BaseModel):
    session_id: str
    dataset_id: str
    route: str
    answer: str
    sql_or_code: Optional[str] = None
    table_preview: Optional[TablePreview] = None
    plotly_json: Optional[Dict[str, Any]] = None
    retries: int = 0
    latency_ms: int = 0
    warning: Optional[str] = None
    confidence: Literal["high", "medium", "check"] = "high"
    verification_note: Optional[str] = None
    cached: bool = False


class ChatMessageOut(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    route: Optional[str] = None
    sql_or_code: Optional[str] = None
    table_preview: Optional[TablePreview] = None
    plotly_json: Optional[Dict[str, Any]] = None
    created_at: datetime


class SessionHistoryResponse(BaseModel):
    session_id: str
    dataset_id: str
    messages: List[ChatMessageOut]


class DashboardItemCreate(BaseModel):
    dataset_id: str
    title: str = Field(..., min_length=1, max_length=200)
    summary: str = ""
    route: str = "sql"
    sql_or_code: Optional[str] = None
    table_preview: Optional[TablePreview] = None
    plotly_json: Optional[Dict[str, Any]] = None


class DashboardItemOut(BaseModel):
    id: str
    dataset_id: str
    title: str
    summary: str
    route: str
    sql_or_code: Optional[str] = None
    table_preview: Optional[TablePreview] = None
    plotly_json: Optional[Dict[str, Any]] = None
    created_at: datetime
    refreshed_at: Optional[datetime] = None


class AlertRuleCreate(BaseModel):
    dataset_id: str
    name: str = Field(..., min_length=1, max_length=160)
    sql_query: str = Field(..., min_length=5, max_length=2000)
    operator: Literal["<", "<=", ">", ">=", "=="] = "<"
    threshold: float


class AlertRuleOut(BaseModel):
    id: str
    dataset_id: str
    name: str
    sql_query: str
    operator: str
    threshold: float
    last_value: Optional[str] = None
    last_status: str
    last_message: Optional[str] = None
    last_checked_at: Optional[datetime] = None
    created_at: datetime


class ExecutiveBriefResponse(BaseModel):
    dataset_id: str
    headline: str
    bullet_points: List[str]
    key_metrics: List[Dict[str, Any]] = Field(default_factory=list)
    anomaly_count: int = 0
    generated_at: datetime


class NaturalAlertRequest(BaseModel):
    dataset_id: str
    instruction: str = Field(..., min_length=5, max_length=500)
    webhook_url: Optional[str] = None


class NaturalAlertDraft(BaseModel):
    name: str
    sql_query: str
    operator: Literal["<", "<=", ">", ">=", "=="]
    threshold: float


class CleanAction(BaseModel):
    id: str
    action_type: Literal["drop_duplicates", "trim_whitespace", "fill_numeric_median", "fill_text_unknown"]
    column: Optional[str] = None
    description: str
    affected_count: int
    risk_level: Literal["low", "medium"] = "low"
    selected_by_default: bool = True


class CleanPlanResponse(BaseModel):
    dataset_id: str
    table_name: str
    original_rows: int
    estimated_rows_after: int
    actions: List[CleanAction]
    note: str = "Preview only. No data has been modified yet."


class CleanApplyRequest(BaseModel):
    approved_action_ids: List[str] = Field(..., min_length=1)
    confirmed: bool = Field(..., description="Explicit human approval required before modifying data.")


class CleanApplyResponse(BaseModel):
    dataset_id: str
    applied_actions: List[str]
    rows_before: int
    rows_after: int
    cells_modified: int
    message: str
