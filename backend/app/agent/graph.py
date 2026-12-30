"""LangGraph Agentic Data Analyst workflow with bounded retries and deterministic charts."""

import json
import logging
import time
from typing import Any, Dict, Generator, List, Optional, TypedDict

import pandas as pd
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from app.agent.llm import invoke_with_retry_and_fallback
from app.core.config import get_settings
from app.core.schemas import ChartSpec, ColumnMeta, PlanDecision, TablePreview
from app.tools.analytics import dispatch_analytics_tool
from app.tools.chart_builder import build_plotly_json, should_render_chart
from app.tools.semantics import is_identifier_meta
from app.tools.sql_executor import execute_readonly_sql
from app.tools.verifier import verify_answer_numbers

logger = logging.getLogger(__name__)


class SynthesisOutput(BaseModel):
    answer: str = Field(..., description="Clear, jargon-free business summary grounded ONLY in the tool output.")
    chart: ChartSpec = Field(default_factory=ChartSpec)


class AgentState(TypedDict, total=False):
    dataset_id: str
    table_name: str
    filename: str
    row_count: int
    dialect: str
    detected_layout: str
    columns: List[ColumnMeta]
    chat_history: List[Dict[str, str]]
    user_message: str

    schema_prompt: str
    plan: Optional[PlanDecision]
    route: str
    sql_or_code: Optional[str]
    result_df: Optional[pd.DataFrame]
    table_preview: Optional[TablePreview]
    analytics_summary: Optional[Dict[str, Any]]
    last_error: Optional[str]
    retries: int
    max_retries: int
    fatal_error: bool

    answer: str
    plotly_json: Optional[Dict[str, Any]]
    warning: Optional[str]
    confidence: str
    verification_note: Optional[str]


def _format_schema_prompt(table_name: str, row_count: int, dialect: str, columns: List[ColumnMeta]) -> str:
    lines = [
        f"Active Table: {table_name} (SQL dialect: {dialect}, total rows: {row_count})",
        "Columns:",
    ]
    for col in columns:
        extras = []
        if col.original_name != col.name:
            extras.append(f"original='{col.original_name}'")
        if col.currency_symbol:
            extras.append(f"currency={col.currency_symbol}")
        if col.null_pct > 0:
            extras.append(f"nulls={col.null_pct}%")
        if col.min_value is not None and col.max_value is not None:
            extras.append(f"range=[{col.min_value}..{col.max_value}]")
        if is_identifier_meta(col):
            extras.append("IDENTIFIER — do NOT compute AVG/SUM/MEAN/STD/MEDIAN; use COUNT/COUNT(DISTINCT)")
        if col.top_values:
            extras.append(f"top_values={col.top_values}")
        elif col.sample_values:
            extras.append(f"samples={col.sample_values}")
        extra_str = f" | {', '.join(extras)}" if extras else ""
        lines.append(f"  - {col.name} ({col.inferred_type} / {col.sql_type}){extra_str}")
    return "\n".join(lines)


def _format_history(chat_history: List[Dict[str, str]]) -> str:
    if not chat_history:
        return "None."
    recent = chat_history[-4:]
    lines = []
    for msg in recent:
        role = msg.get("role", "user").upper()
        content = msg.get("content", "")
        if len(content) > 280:
            content = content[:280] + "..."
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


def load_context_node(state: AgentState) -> Dict[str, Any]:
    schema_prompt = _format_schema_prompt(
        state["table_name"],
        state["row_count"],
        state.get("dialect", "postgresql"),
        state["columns"],
    )
    return {
        "schema_prompt": schema_prompt,
        "retries": 0,
        "last_error": None,
        "fatal_error": False,
        "max_retries": get_settings().max_agent_retries,
    }


def plan_and_route_node(state: AgentState) -> Dict[str, Any]:
    history_text = _format_history(state.get("chat_history", []))
    error_note = ""
    if state.get("last_error"):
        error_note = (
            f"\nPREVIOUS ATTEMPT FAILED (attempt {state.get('retries', 0)}/{state.get('max_retries', 3)}).\n"
            f"Previous query/code:\n{state.get('sql_or_code') or ''}\n"
            f"Exact error:\n{state['last_error']}\n"
            "Fix the query/tool call carefully so it succeeds against the exact column names and dialect above.\n"
        )

    system_prompt = (
        "You are an expert data analyst planner. The user may write in English, Gujarati, or Gujlish "
        "(mixed Gujarati + English, e.g. 'top 5 city nu total sales batavo' or 'કુલ વેચાણ કેટલું છે'). "
        "Understand their intent accurately and map it to the exact schema column names. "
        "Given a dataset schema, recent conversation, and the user's question, choose ONE route:\n"
        "1. 'sql' — for aggregations, filters, rankings, top-N, totals, averages, comparisons, counts, group-bys, or date trends.\n"
        "   - Write a single valid read-only SELECT or WITH query using ONLY the active table name.\n"
        "   - Match exact column names and categorical values from top_values (use ILIKE/LOWER for safer text filtering).\n"
        "   - Always alias computed columns clearly (e.g., total_sales).\n"
        "2. 'analytics' — for summary statistics, correlation matrix, outlier/anomaly detection, or time-series forecasting.\n"
        "   - Choose analytics_tool from: summary_stats, correlation_matrix, detect_anomalies, forecast_timeseries.\n"
        "   - Put optional column names/params in analytics_params.\n"
        "3. 'direct' — for greetings, schema questions answerable directly from metadata, clarifying follow-ups, "
        "or nonsensical requests like computing AVG/SUM/MEAN/MEDIAN/STD on an IDENTIFIER column (such as emp_id, employee_id, zip, or phone).\n"
        "   - When asked to average/sum an IDENTIFIER column, choose route='direct' and explain clearly why it is not meaningful, "
        "suggesting COUNT(DISTINCT <col>) or analyzing a real numeric metric column instead.\n"
        "   - Provide direct_answer.\n"
        "Never write DROP, DELETE, UPDATE, INSERT, or reference any table other than the active table."
    )

    user_prompt = (
        f"{state['schema_prompt']}\n\n"
        f"Conversation History:\n{history_text}\n"
        f"{error_note}\n"
        f"User Question: {state['user_message']}"
    )

    def _call(llm):
        structured = llm.with_structured_output(PlanDecision)
        return structured.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])

    decision: PlanDecision = invoke_with_retry_and_fallback(_call, temperature=0.0)
    return {
        "plan": decision,
        "route": decision.route,
    }


def _is_non_retryable_db_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "insufficientprivilege",
            "insufficient privilege",
            "permission denied",
            "authentication failed",
            "password authentication",
            "connection refused",
            "could not translate host name",
            "is not configured",
        )
    )


def execute_tool_node(state: AgentState) -> Dict[str, Any]:
    plan = state.get("plan")
    if plan is None:
        return {"last_error": "Planner did not produce a decision.", "retries": state.get("retries", 0) + 1}

    table_name = state["table_name"]
    columns = state["columns"]

    if plan.route == "direct":
        return {
            "route": "direct",
            "answer": plan.direct_answer or "I need a bit more detail to answer that.",
            "last_error": None,
            "fatal_error": False,
            "sql_or_code": None,
            "result_df": None,
            "table_preview": None,
            "analytics_summary": None,
        }

    try:
        if plan.route == "sql":
            if not plan.sql_query:
                raise ValueError("Route 'sql' selected but sql_query was empty.")
            df, preview, safe_sql = execute_readonly_sql(plan.sql_query, table_name)
            return {
                "route": "sql",
                "result_df": df,
                "table_preview": preview,
                "sql_or_code": safe_sql,
                "analytics_summary": None,
                "last_error": None,
                "fatal_error": False,
            }

        if plan.route == "analytics":
            tool_name = plan.analytics_tool or "summary_stats"
            df, preview, code_desc, summary = dispatch_analytics_tool(
                tool_name, table_name, columns, plan.analytics_params or {}
            )
            return {
                "route": "analytics",
                "result_df": df,
                "table_preview": preview,
                "sql_or_code": code_desc,
                "analytics_summary": summary,
                "last_error": None,
                "fatal_error": False,
            }

        raise ValueError(f"Unsupported route: {plan.route}")
    except Exception as exc:
        logger.warning("Tool execution error (route=%s): %s", plan.route, exc)
        is_fatal = _is_non_retryable_db_error(exc)
        return {
            "last_error": str(exc),
            "fatal_error": is_fatal,
            "sql_or_code": plan.sql_query or f"-- analytics:{plan.analytics_tool}",
            "retries": state.get("retries", 0) + (0 if is_fatal else 1),
        }


def _route_after_execute(state: AgentState) -> str:
    if state.get("route") == "direct" and not state.get("last_error"):
        return "done"
    if state.get("last_error"):
        if state.get("fatal_error"):
            return "fail_explain"
        if state.get("retries", 0) < state.get("max_retries", 3):
            return "retry"
        return "fail_explain"
    return "explain"


def generate_chart_and_explain_node(state: AgentState) -> Dict[str, Any]:
    if state.get("last_error"):
        if state.get("fatal_error"):
            msg = (
                "Database access error while reading your dataset. "
                "Please refresh the page or check the database connection health."
            )
        else:
            msg = (
                "I wasn't able to run that analysis cleanly after "
                f"{state.get('retries', 0)} attempts. Last error: {state['last_error']}. "
                "Try rephrasing your question or specifying the exact column names from the sidebar."
            )
        return {
            "answer": msg,
            "plotly_json": None,
            "warning": state["last_error"] if state.get("fatal_error") else f"Query failed after {state.get('retries', 0)} retries.",
            "confidence": "check",
            "verification_note": "Query execution failed — review details.",
        }

    df = state.get("result_df")
    preview = state.get("table_preview")
    analytics_summary = state.get("analytics_summary")

    # Fast path 1: 0-row SQL results skip the 2nd LLM call!
    if (
        state.get("route") == "sql"
        and preview is not None
        and len(preview.rows) == 0
        and not analytics_summary
    ):
        return {
            "answer": "No matching records were found in your dataset for that query.",
            "plotly_json": None,
            "warning": None,
            "confidence": "high",
            "verification_note": "Verified — 0 rows matched.",
        }

    # Fast path 2: single-row scalar SQL results (e.g., COUNT(*), SUM(...)) skip the 2nd LLM call!
    if (
        state.get("route") == "sql"
        and preview is not None
        and len(preview.rows) == 1
        and len(preview.columns) <= 4
        and not analytics_summary
    ):
        row = preview.rows[0]
        parts = []
        for col, val in row.items():
            label = col.replace("_", " ").capitalize()
            if isinstance(val, (int, float)):
                parts.append(f"{label}: {val:,.2f}" if isinstance(val, float) else f"{label}: {val:,}")
            else:
                parts.append(f"{label}: {val}")
        answer = "Result — " + ", ".join(parts) + "."
        return {
            "answer": answer,
            "plotly_json": None,
            "warning": None,
            "confidence": "high",
            "verification_note": "Exact SQL result.",
        }

    preview_rows_text = json.dumps(preview.rows[:15], default=str) if preview else "[]"
    preview_cols = preview.columns if preview else []
    truncated_note = (
        f"Note: result was truncated to {preview.returned_rows} rows."
        if (preview and preview.truncated)
        else f"Total returned rows: {preview.returned_rows if preview else 0}."
    )

    alt_metrics = [
        c.name for c in state.get("columns", [])
        if not is_identifier_meta(c) and c.inferred_type in ("integer", "float", "currency")
    ]
    metrics_note = f"Available numeric metrics: {alt_metrics}." if len(alt_metrics) >= 2 else ""

    system_prompt = (
        "You are a friendly, plain-English data analyst writing for a non-technical business user. "
        "Explain the answer clearly in 1-3 short, simple sentences using ONLY the numbers from the data preview or analytics summary. "
        "Rules for simple language:\n"
        "- If the user asks in Gujarati or Gujlish, understand it accurately; reply clearly in simple English "
        "(or simple Gujarati if the entire question is written in Gujarati script).\n"
        "- Avoid heavy jargon (if mentioning correlation or outliers, explain briefly what it means in everyday words).\n"
        "- Format money and percentages clearly when obvious (e.g., 47,927.65 or 23.55%).\n"
        "- Assumption transparency: for ANY ambiguous question (such as 'top 5', 'best', 'worst', 'compare', "
        "or unspecified metric/filter/period) where multiple valid options exist, clearly state the metric or rule you chose "
        "and briefly offer 1-2 other options (e.g., 'Ranked by mar_cap_crore — want to see this by sales_qtr_crore instead?').\n"
        "- Do NOT invent numbers, add filler, or claim permanent memory across future threads.\n"
        "Rules for ChartSpec (only column names, never data arrays):\n"
        "- Set should_chart=false for simple lookups ('what is X and Y?'), key-value rows, fewer than 3 rows, "
        "or metrics with incompatible units/scales (like dollars alongside percentages/ratios such as NPV and IRR).\n"
        "- Set should_chart=true ONLY when there is a meaningful comparison, ranking, trend, or distribution."
    )

    user_prompt = (
        f"User Question: {state['user_message']}\n"
        f"Route: {state.get('route')}\n"
        f"{metrics_note}\n"
        f"Result Columns: {preview_cols}\n"
        f"{truncated_note}\n"
        f"Analytics Summary: {json.dumps(analytics_summary, default=str) if analytics_summary else 'None'}\n"
        f"Result Rows (up to 15):\n{preview_rows_text}"
    )

    def _call(llm):
        structured = llm.with_structured_output(SynthesisOutput)
        return structured.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])

    synthesis: SynthesisOutput = invoke_with_retry_and_fallback(_call, temperature=0.0)

    plotly_json = None
    if (
        df is not None
        and not df.empty
        and should_render_chart(
            df,
            synthesis.chart,
            user_message=state.get("user_message", ""),
            detected_layout=state.get("detected_layout", "vertical"),
        )
    ):
        try:
            plotly_json = build_plotly_json(df, synthesis.chart)
        except Exception as exc:
            logger.warning("Chart build failed: %s", exc)

    verification = verify_answer_numbers(
        synthesis.answer,
        preview,
        analytics_summary=analytics_summary,
        row_count=state.get("row_count", 0),
        retries=int(state.get("retries", 0)),
        user_message=state.get("user_message", ""),
    )

    warning = "Results were truncated at the safety row limit." if (preview and preview.truncated) else None
    return {
        "answer": synthesis.answer,
        "plotly_json": plotly_json,
        "warning": warning,
        "confidence": verification["confidence"],
        "verification_note": verification["verification_note"],
    }


def build_agent_graph():
    graph = StateGraph(AgentState)
    graph.add_node("load_context", load_context_node)
    graph.add_node("plan_and_route", plan_and_route_node)
    graph.add_node("execute_tool", execute_tool_node)
    graph.add_node("generate_chart_and_explain", generate_chart_and_explain_node)

    graph.set_entry_point("load_context")
    graph.add_edge("load_context", "plan_and_route")
    graph.add_edge("plan_and_route", "execute_tool")
    graph.add_conditional_edges(
        "execute_tool",
        _route_after_execute,
        {
            "done": END,
            "retry": "plan_and_route",
            "explain": "generate_chart_and_explain",
            "fail_explain": "generate_chart_and_explain",
        },
    )
    graph.add_edge("generate_chart_and_explain", END)
    return graph.compile()


_COMPILED_GRAPH = None


def get_agent_graph():
    global _COMPILED_GRAPH
    if _COMPILED_GRAPH is None:
        _COMPILED_GRAPH = build_agent_graph()
    return _COMPILED_GRAPH


def run_analyst_agent(initial_state: AgentState) -> Dict[str, Any]:
    start = time.perf_counter()
    graph = get_agent_graph()
    final_state = graph.invoke(initial_state)
    latency_ms = int((time.perf_counter() - start) * 1000)
    final_state["latency_ms"] = latency_ms
    logger.info(
        "Agent finished (route=%s, retries=%d, total=%dms)",
        final_state.get("route"),
        int(final_state.get("retries", 0)),
        latency_ms,
    )
    return final_state


def stream_analyst_agent(initial_state: AgentState) -> Generator[Dict[str, Any], None, None]:
    """Yield live step status events while executing the LangGraph workflow."""
    start = time.perf_counter()
    last_ts = start
    node_timings: List[str] = []
    graph = get_agent_graph()
    status_labels = {
        "load_context": "Loading dataset schema & conversation context...",
        "plan_and_route": "Planning query strategy...",
        "execute_tool": "Executing safe read-only analysis...",
        "generate_chart_and_explain": "Building chart & writing explanation...",
    }

    accumulated: Dict[str, Any] = dict(initial_state)
    for event in graph.stream(initial_state, stream_mode="updates"):
        for node_name, update in event.items():
            now = time.perf_counter()
            node_timings.append(f"{node_name}={int((now - last_ts) * 1000)}ms")
            last_ts = now
            accumulated.update(update)
            yield {
                "type": "status",
                "node": node_name,
                "message": status_labels.get(node_name, node_name),
                "retries": accumulated.get("retries", 0),
                "route": accumulated.get("route"),
            }

    total_ms = int((time.perf_counter() - start) * 1000)
    accumulated["latency_ms"] = total_ms
    logger.info(
        "Agent stream finished (route=%s, retries=%d, total=%dms | %s)",
        accumulated.get("route"),
        int(accumulated.get("retries", 0)),
        total_ms,
        ", ".join(node_timings),
    )
    yield {"type": "final", "state": accumulated}
