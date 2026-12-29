"""Business features router: KPI Dashboard, Threshold Alerts, Executive Brief, and HTML Report Export."""

from datetime import datetime, timezone
import html
import json
import logging
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
import pandas as pd
from sqlalchemy.orm import Session

from app.core.schemas import (
    AlertRuleCreate,
    AlertRuleOut,
    CleanApplyRequest,
    CleanApplyResponse,
    CleanPlanResponse,
    ColumnMeta,
    DashboardItemCreate,
    DashboardItemOut,
    ExecutiveBriefResponse,
    NaturalAlertDraft,
    NaturalAlertRequest,
    TablePreview,
)
from app.db.connection import get_write_session
from app.db.models import AlertRule, ChatSession, DashboardItem, Dataset
from app.tools.analytics import run_detect_anomalies, run_summary_stats
from app.tools.cleaner import apply_cleaning_plan, build_cleaning_plan
from app.tools.semantics import is_measurable_numeric
from app.tools.sql_executor import SQLSecurityError, execute_readonly_sql, validate_sql_query

logger = logging.getLogger(__name__)
router = APIRouter()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_dashboard_out(item: DashboardItem) -> DashboardItemOut:
    return DashboardItemOut(
        id=item.id,
        dataset_id=item.dataset_id,
        title=item.title,
        summary=item.summary,
        route=item.route,
        sql_or_code=item.sql_or_code,
        table_preview=TablePreview(**item.table_preview_json) if item.table_preview_json else None,
        plotly_json=item.plotly_json,
        created_at=item.created_at,
        refreshed_at=item.refreshed_at,
    )


def _to_alert_out(rule: AlertRule) -> AlertRuleOut:
    return AlertRuleOut(
        id=rule.id,
        dataset_id=rule.dataset_id,
        name=rule.name,
        sql_query=rule.sql_query,
        operator=rule.operator,
        threshold=float(rule.threshold),
        last_value=rule.last_value,
        last_status=rule.last_status,
        last_message=rule.last_message,
        last_checked_at=rule.last_checked_at,
        created_at=rule.created_at,
    )


# ---------------------------------------------------------------------------
# 1. Live KPI Dashboard (Pin & Refresh Charts/Insights)
# ---------------------------------------------------------------------------
@router.get("/dashboard/{dataset_id}", response_model=List[DashboardItemOut])
def list_dashboard_items(dataset_id: str, db: Session = Depends(get_write_session)):
    items = (
        db.query(DashboardItem)
        .filter(DashboardItem.dataset_id == dataset_id)
        .order_by(DashboardItem.created_at.desc())
        .all()
    )
    return [_to_dashboard_out(i) for i in items]


@router.post("/dashboard", response_model=DashboardItemOut)
def pin_dashboard_item(payload: DashboardItemCreate, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    item = DashboardItem(
        dataset_id=payload.dataset_id,
        title=payload.title.strip(),
        summary=payload.summary,
        route=payload.route,
        sql_or_code=payload.sql_or_code,
        table_preview_json=payload.table_preview.model_dump() if payload.table_preview else None,
        plotly_json=payload.plotly_json,
        refreshed_at=_utcnow(),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _to_dashboard_out(item)


@router.post("/dashboard/{item_id}/refresh", response_model=DashboardItemOut)
def refresh_dashboard_item(item_id: str, db: Session = Depends(get_write_session)):
    item = db.query(DashboardItem).filter(DashboardItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Dashboard item not found.")

    ds = db.query(Dataset).filter(Dataset.id == item.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Parent dataset not found.")

    # Only re-execute pure SQL cards (skip commented analytics scripts)
    if item.sql_or_code and item.route == "sql" and not item.sql_or_code.lstrip().startswith("--"):
        try:
            _df, preview, safe_sql = execute_readonly_sql(item.sql_or_code, ds.table_name)
            item.sql_or_code = safe_sql
            item.table_preview_json = preview.model_dump()
            item.refreshed_at = _utcnow()
            db.commit()
            db.refresh(item)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Refresh failed: {exc}")
    else:
        item.refreshed_at = _utcnow()
        db.commit()
        db.refresh(item)

    return _to_dashboard_out(item)


@router.delete("/dashboard/{item_id}")
def delete_dashboard_item(item_id: str, db: Session = Depends(get_write_session)):
    item = db.query(DashboardItem).filter(DashboardItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Dashboard item not found.")
    db.delete(item)
    db.commit()
    return {"deleted": True, "id": item_id}


# ---------------------------------------------------------------------------
# 2. Scheduled / On-Demand Threshold Alerts
# ---------------------------------------------------------------------------
def _compare(val: float, operator: str, threshold: float) -> bool:
    if operator == "<":
        return val < threshold
    if operator == "<=":
        return val <= threshold
    if operator == ">":
        return val > threshold
    if operator == ">=":
        return val >= threshold
    return val == threshold


def _evaluate_rule(rule: AlertRule, table_name: str) -> None:
    rule.last_checked_at = _utcnow()
    try:
        df, _preview, safe_sql = execute_readonly_sql(rule.sql_query, table_name, max_rows=10)
        rule.sql_query = safe_sql
        if df.empty or df.shape[1] == 0:
            rule.last_status = "error"
            rule.last_value = None
            rule.last_message = "Query returned no value."
            return
        raw_val = df.iloc[0, 0]
        num_val = float(pd.to_numeric(raw_val, errors="raise"))
        threshold = float(rule.threshold)
        triggered = _compare(num_val, rule.operator, threshold)
        rule.last_value = f"{num_val:,.4g}"
        rule.last_status = "triggered" if triggered else "ok"
        if triggered:
            rule.last_message = f"ALERT: {num_val:,.2f} {rule.operator} {threshold:,.2f}"
        else:
            rule.last_message = f"Healthy: {num_val:,.2f} (rule: {rule.operator} {threshold:,.2f})"
    except Exception as exc:
        rule.last_status = "error"
        rule.last_value = None
        rule.last_message = str(exc)


@router.get("/alerts/{dataset_id}", response_model=List[AlertRuleOut])
def list_alerts(dataset_id: str, db: Session = Depends(get_write_session)):
    rules = (
        db.query(AlertRule)
        .filter(AlertRule.dataset_id == dataset_id)
        .order_by(AlertRule.created_at.desc())
        .all()
    )
    return [_to_alert_out(r) for r in rules]


@router.post("/alerts", response_model=AlertRuleOut)
def create_alert(payload: AlertRuleCreate, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    try:
        safe_sql = validate_sql_query(payload.sql_query, ds.table_name)
    except SQLSecurityError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid alert SQL: {exc}")

    rule = AlertRule(
        dataset_id=payload.dataset_id,
        name=payload.name.strip(),
        sql_query=safe_sql,
        operator=payload.operator,
        threshold=str(payload.threshold),
        last_status="pending",
    )
    _evaluate_rule(rule, ds.table_name)
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return _to_alert_out(rule)


@router.post("/alerts/{rule_id}/run", response_model=AlertRuleOut)
def run_single_alert(rule_id: str, db: Session = Depends(get_write_session)):
    rule = db.query(AlertRule).filter(AlertRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Alert rule not found.")
    ds = db.query(Dataset).filter(Dataset.id == rule.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Parent dataset not found.")

    _evaluate_rule(rule, ds.table_name)
    db.commit()
    db.refresh(rule)
    return _to_alert_out(rule)


@router.post("/alerts/{dataset_id}/run-all", response_model=List[AlertRuleOut])
def run_all_alerts(dataset_id: str, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    rules = db.query(AlertRule).filter(AlertRule.dataset_id == dataset_id).all()
    for rule in rules:
        _evaluate_rule(rule, ds.table_name)
    db.commit()
    return [_to_alert_out(r) for r in rules]


@router.delete("/alerts/{rule_id}")
def delete_alert(rule_id: str, db: Session = Depends(get_write_session)):
    rule = db.query(AlertRule).filter(AlertRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Alert rule not found.")
    db.delete(rule)
    db.commit()
    return {"deleted": True, "id": rule_id}


# ---------------------------------------------------------------------------
# 3. One-Click Executive Brief (Deterministic, Zero LLM Quota Burn)
# ---------------------------------------------------------------------------
@router.post("/datasets/{dataset_id}/brief", response_model=ExecutiveBriefResponse)
def generate_executive_brief(dataset_id: str, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    cols = [ColumnMeta(**c) for c in (ds.column_schema_json or {}).get("columns", [])]
    quality = ds.quality_report_json or {}
    bullets: List[str] = []
    key_metrics: List[Dict[str, Any]] = [
        {"label": "Total Rows", "value": f"{ds.row_count:,}"},
        {"label": "Columns", "value": str(len(cols))},
        {"label": "Duplicate Rows", "value": str(quality.get("duplicate_rows", 0))},
    ]
    anomaly_count = 0

    num_cols = [c for c in cols if is_measurable_numeric(c)]
    cat_cols = [c for c in cols if c.inferred_type == "text" and 1 < c.unique_count <= 25]

    if num_cols:
        try:
            stats_df, _pv, _code, _sum = run_summary_stats(ds.table_name, cols)
            for row in stats_df.head(2).to_dict(orient="records"):
                col_name = row["column"]
                key_metrics.append({"label": f"Avg {col_name}", "value": f"{row['mean']:,.2f}"})
                bullets.append(
                    f"{col_name}: average {row['mean']:,.2f}, median {row['median']:,.2f}, "
                    f"ranging from {row['min']:,.2f} to {row['max']:,.2f}."
                )
        except Exception as exc:
            logger.warning("Brief summary_stats skipped: %s", exc)

        try:
            primary_num = num_cols[0].name
            _out_df, _pv, _code, anom_summary = run_detect_anomalies(
                ds.table_name, cols, target_column=primary_num
            )
            anomaly_count = int(anom_summary.get("outlier_count", 0))
            key_metrics.append({"label": f"Outliers ({primary_num})", "value": str(anomaly_count)})
            bullets.append(
                f"Anomaly scan flagged {anomaly_count} outlier(s) in {primary_num} "
                f"(outside IQR bounds {anom_summary.get('iqr_lower', 0):,.2f} to {anom_summary.get('iqr_upper', 0):,.2f})."
            )
        except Exception as exc:
            logger.warning("Brief anomaly check skipped: %s", exc)

    if cat_cols and num_cols:
        cat = cat_cols[0].name
        metric = num_cols[0].name
        try:
            q = (
                f'SELECT "{cat}", SUM("{metric}") AS total_val FROM "{ds.table_name}" '
                f'GROUP BY "{cat}" ORDER BY total_val DESC LIMIT 3'
            )
            top_df, _pv, _sql = execute_readonly_sql(q, ds.table_name, max_rows=5)
            if not top_df.empty:
                leaders = ", ".join(
                    f"{r[cat]} ({float(r['total_val']):,.2f})"
                    for r in top_df.to_dict(orient="records")
                    if r.get("total_val") is not None
                )
                if leaders:
                    bullets.append(f"Top {cat} drivers by total {metric}: {leaders}.")
        except Exception as exc:
            logger.warning("Brief category breakdown skipped: %s", exc)

    null_cols = [c.name for c in cols if c.null_pct > 0]
    if null_cols:
        bullets.append(f"Data quality note: missing values found in {', '.join(null_cols[:5])}.")
    else:
        bullets.append("Data quality note: zero missing values detected across all columns.")

    headline = f"Executive Brief — {ds.original_filename}"
    return ExecutiveBriefResponse(
        dataset_id=ds.id,
        headline=headline,
        bullet_points=bullets,
        key_metrics=key_metrics[:6],
        anomaly_count=anomaly_count,
        generated_at=_utcnow(),
    )


# ---------------------------------------------------------------------------
# 4. One-Click Printable Executive HTML Report (Save as PDF via Browser)
# ---------------------------------------------------------------------------
@router.get("/sessions/{session_id}/report", response_class=HTMLResponse)
def export_session_report(session_id: str, db: Session = Depends(get_write_session)):
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    ds = db.query(Dataset).filter(Dataset.id == session.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    generated_str = _utcnow().strftime("%Y-%m-%d %H:%M UTC")
    cards_html: List[str] = []
    chart_scripts: List[str] = []

    for idx, msg in enumerate(session.messages):
        if msg.role == "user":
            cards_html.append(
                f'<div class="q-block"><strong>Question:</strong> {html.escape(msg.content)}</div>'
            )
            continue

        table_html = ""
        if msg.table_preview_json and msg.table_preview_json.get("rows"):
            t_cols = msg.table_preview_json.get("columns", [])
            t_rows = msg.table_preview_json.get("rows", [])[:20]
            head = "".join(f"<th>{html.escape(str(c))}</th>" for c in t_cols)
            body = "".join(
                "<tr>" + "".join(f"<td>{html.escape('' if r.get(c) is None else str(r.get(c)))}</td>" for c in t_cols) + "</tr>"
                for r in t_rows
            )
            table_html = f'<div class="tbl-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'

        chart_html = ""
        if msg.plotly_json:
            div_id = f"chart_{idx}"
            spec_json = json.dumps(msg.plotly_json).replace("</", "<\\/")
            chart_html = f'<div id="{div_id}" class="chart"></div>'
            chart_scripts.append(
                f"Plotly.newPlot('{div_id}', ({spec_json}).data, Object.assign(({spec_json}).layout || {{}}, {{template: 'plotly_white', paper_bgcolor: '#fff', plot_bgcolor: '#f8fafc'}}), {{responsive: true, displaylogo: false}});"
            )

        sql_html = ""
        if msg.sql_or_code:
            sql_html = f'<pre class="sql">{html.escape(msg.sql_or_code)}</pre>'

        cards_html.append(
            f'<div class="a-block">'
            f'<div class="badge">{html.escape((msg.route or "answer").upper())}</div>'
            f'<p>{html.escape(msg.content)}</p>'
            f'{chart_html}{table_html}{sql_html}'
            f'</div>'
        )

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Executive Report — {html.escape(ds.original_filename)}</title>
  <script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; color: #0f172a; max-width: 960px; margin: 0 auto; padding: 32px 24px; line-height: 1.55; }}
    .hdr {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #e2e8f0; padding-bottom: 16px; margin-bottom: 24px; }}
    .hdr h1 {{ margin: 0 0 4px; font-size: 24px; }}
    .meta {{ color: #475569; font-size: 13px; }}
    .print-btn {{ background: #4f46e5; color: #fff; border: none; padding: 9px 14px; border-radius: 7px; cursor: pointer; font-weight: 600; }}
    .q-block {{ background: #eef2ff; border-left: 4px solid #4f46e5; padding: 10px 14px; border-radius: 6px; margin: 20px 0 8px; }}
    .a-block {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px 16px; margin-bottom: 18px; break-inside: avoid; }}
    .badge {{ display: inline-block; font-size: 10px; font-weight: 700; letter-spacing: .05em; background: #e0e7ff; color: #3730a3; padding: 2px 7px; border-radius: 4px; margin-bottom: 6px; }}
    .chart {{ width: 100%; height: 320px; margin: 12px 0; }}
    .tbl-wrap {{ overflow-x: auto; margin: 12px 0; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
    th, td {{ border: 1px solid #e2e8f0; padding: 6px 8px; text-align: left; }}
    th {{ background: #f8fafc; }}
    .sql {{ background: #0f172a; color: #bae6fd; padding: 10px 12px; border-radius: 6px; font-size: 11px; overflow-x: auto; }}
    @media print {{ .print-btn {{ display: none; }} body {{ padding: 0; }} }}
  </style>
</head>
<body>
  <div class="hdr">
    <div>
      <h1>Executive Analytics Report</h1>
      <div class="meta">Dataset: <strong>{html.escape(ds.original_filename)}</strong> • {ds.row_count:,} rows • Generated {generated_str}</div>
    </div>
    <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
  </div>
  {''.join(cards_html)}
  <script>{''.join(chart_scripts)}</script>
</body>
</html>"""

    return HTMLResponse(content=doc)


# ---------------------------------------------------------------------------
# 5. Free-Tier Maintenance: TTL Cleanup of Old Datasets (protects 500 MB DB cap)
# ---------------------------------------------------------------------------
@router.post("/maintenance/cleanup")
def cleanup_expired_datasets(days: int = 30, db: Session = Depends(get_write_session)):
    from datetime import timedelta
    from sqlalchemy import text
    from app.db.connection import get_write_engine

    if days < 1:
        raise HTTPException(status_code=400, detail="days must be >= 1.")

    cutoff = _utcnow() - timedelta(days=days)
    expired = db.query(Dataset).filter(Dataset.created_at < cutoff).all()
    dropped = []
    engine = get_write_engine()

    for ds in expired:
        tbl = ds.table_name
        db.delete(ds)
        db.commit()
        if tbl.startswith("dataset_"):
            try:
                with engine.begin() as conn:
                    conn.execute(text(f'DROP TABLE IF EXISTS "{tbl}"'))
            except Exception as exc:
                logger.warning("Cleanup failed dropping %s: %s", tbl, exc)
        dropped.append({"id": ds.id, "filename": ds.original_filename, "table_name": tbl})

    return {"cleaned_count": len(dropped), "cutoff_days": days, "dropped": dropped}


# ---------------------------------------------------------------------------
# 6. Plain-English Alert Builder + Optional Webhook Trigger
# ---------------------------------------------------------------------------
def _send_webhook_notification(webhook_url: str, rule: AlertRule, filename: str) -> None:
    if not webhook_url or not webhook_url.startswith(("http://", "https://")):
        return
    try:
        import urllib.request

        payload = json.dumps(
            {
                "text": f"[Ledger Alert] {rule.name} ({filename}): {rule.last_message}",
                "rule": rule.name,
                "dataset": filename,
                "status": rule.last_status,
                "value": rule.last_value,
                "message": rule.last_message,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:
        logger.warning("Webhook delivery failed for %s: %s", rule.name, exc)


@router.post("/alerts/from-text", response_model=AlertRuleOut)
def create_alert_from_text(payload: NaturalAlertRequest, db: Session = Depends(get_write_session)):
    from langchain_core.messages import HumanMessage, SystemMessage
    from app.agent.llm import invoke_with_retry_and_fallback

    ds = db.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    cols = [ColumnMeta(**c) for c in (ds.column_schema_json or {}).get("columns", [])]
    col_lines = "\n".join(f"- {c.name} ({c.inferred_type})" for c in cols)
    sys_msg = (
        "Convert the user's plain-English alert rule into a single read-only SQL query returning ONE numeric value "
        f"from ONLY table \"{ds.table_name}\", plus operator (<, <=, >, >=, ==), numeric threshold, and short name."
    )
    user_msg = f"Columns:\n{col_lines}\n\nInstruction: {payload.instruction}"

    def _call(llm):
        structured = llm.with_structured_output(NaturalAlertDraft)
        return structured.invoke([SystemMessage(content=sys_msg), HumanMessage(content=user_msg)])

    try:
        draft: NaturalAlertDraft = invoke_with_retry_and_fallback(_call, temperature=0.0)
        safe_sql = validate_sql_query(draft.sql_query, ds.table_name)
    except SQLSecurityError as exc:
        raise HTTPException(status_code=400, detail=f"Generated SQL failed safety check: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not convert instruction to alert: {exc}")

    rule = AlertRule(
        dataset_id=ds.id,
        name=draft.name.strip()[:160],
        sql_query=safe_sql,
        operator=draft.operator,
        threshold=str(draft.threshold),
        last_status="pending",
    )
    _evaluate_rule(rule, ds.table_name)
    db.add(rule)
    db.commit()
    db.refresh(rule)

    if rule.last_status == "triggered" and payload.webhook_url:
        _send_webhook_notification(payload.webhook_url, rule, ds.original_filename)

    return _to_alert_out(rule)


# ---------------------------------------------------------------------------
# 7. Human-in-the-Loop AI Data Cleaner (Preview Plan -> Explicit Approval -> Apply)
# ---------------------------------------------------------------------------
@router.post("/datasets/{dataset_id}/clean/plan", response_model=CleanPlanResponse)
def preview_clean_plan(dataset_id: str, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    cols = [ColumnMeta(**c) for c in (ds.column_schema_json or {}).get("columns", [])]
    try:
        return build_cleaning_plan(ds.id, ds.table_name, cols)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to analyze dataset: {exc}")


@router.post("/datasets/{dataset_id}/clean/apply", response_model=CleanApplyResponse)
def confirm_and_apply_clean_plan(
    dataset_id: str,
    payload: CleanApplyRequest,
    db: Session = Depends(get_write_session),
):
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Human confirmation required: set confirmed=true after reviewing the cleaning plan.",
        )

    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    cols = [ColumnMeta(**c) for c in (ds.column_schema_json or {}).get("columns", [])]

    try:
        resp, new_cols_dump, new_row_count, new_dups = apply_cleaning_plan(
            ds.id,
            ds.table_name,
            cols,
            approved_action_ids=payload.approved_action_ids,
            confirmed=payload.confirmed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Data cleaning failed for %s", ds.id)
        raise HTTPException(status_code=500, detail=f"Failed to apply cleaning plan: {exc}")

    ds.row_count = new_row_count
    ds.column_schema_json = {"columns": new_cols_dump}
    qr = dict(ds.quality_report_json or {})
    qr["total_rows"] = new_row_count
    qr["duplicate_rows"] = new_dups
    qr["columns_with_nulls"] = sum(1 for c in new_cols_dump if c.get("null_count", 0) > 0)
    ds.quality_report_json = qr
    db.commit()
    from app.core.cache import query_cache
    query_cache.invalidate_dataset(ds.id)
    return resp
