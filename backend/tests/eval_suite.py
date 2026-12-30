"""Golden evaluation suite (fast, zero-hang, offline SQLite verification)."""

from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile

tmp_dir = tempfile.mkdtemp(prefix="ada_eval_")
db_path = os.path.join(tmp_dir, "eval.db")
os.environ["INGEST_DB_URL"] = f"sqlite:///{db_path}"
os.environ["READONLY_DB_URL"] = f"sqlite:///{db_path}"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.agent.graph import get_agent_graph
from app.api.business_routes import (
    cleanup_expired_datasets,
    create_alert,
    export_session_report,
    generate_executive_brief,
    pin_dashboard_item,
    refresh_dashboard_item,
)
from app.core.schemas import AlertRuleCreate, ChartSpec, DashboardItemCreate
from app.db.connection import create_write_session
from app.db.models import ChatMessage, ChatSession, Dataset, init_db
from app.tools.analytics import dispatch_analytics_tool
from app.tools.chart_builder import build_plotly_json
from app.tools.ingestion import ingest_file
from app.tools.sql_executor import SQLSecurityError, execute_readonly_sql, validate_sql_query


def main():
    passed = 0

    def check(name: str, condition: bool, detail: str = ""):
        nonlocal passed
        if not condition:
            raise AssertionError(f"[FAIL] {name}: {detail}")
        passed += 1
        print(f"[PASS] {name}")

    # 1. Database initialization
    init_db()
    check("db.init_tables", True)

    # 2. Messy CSV ingestion (preamble row, duplicate headers, INR currency, DD/MM/YYYY dates, booleans)
    messy_csv = (
        "Quarterly Export Report\n"
        "\n"
        "Order Date,City ,Revenue (INR),Revenue (INR),Active?\n"
        "15/01/2026,Surat,\"₹1,200.50\",100,yes\n"
        "16/02/2026,Mumbai,\"₹2,500.00\",200,no\n"
        "18/03/2026,Surat,\"₹3,100.25\",150,yes\n"
        "20/04/2026,Delhi,\"₹15,000.00\",900,yes\n"
        "22/05/2026,Surat,\"₹2,900.00\",180,yes\n"
        "25/06/2026,Mumbai,\"₹4,100.00\",220,no\n"
    ).encode("utf-8")

    ing = ingest_file(messy_csv, "sales_messy.csv")
    tbl = ing["table_name"]
    cols = ing["columns"]
    col_names = [c.name for c in cols]

    check("ingest.row_count", ing["row_count"] == 6, str(ing["row_count"]))
    check("ingest.preamble_skipped", ing["quality_report"].header_row_index == 2)
    check("ingest.duplicate_headers", "revenue_inr" in col_names and "revenue_inr_2" in col_names)
    rev_col = next(c for c in cols if c.name == "revenue_inr")
    check("ingest.currency_detection", rev_col.inferred_type == "currency" and rev_col.currency_symbol == "₹")
    city_col = next(c for c in cols if c.name == "city")
    check("ingest.categorical_top_values", "Surat" in city_col.top_values)

    # Save metadata row
    db = create_write_session()
    ds = Dataset(
        id=ing["id"],
        table_name=tbl,
        original_filename=ing["original_filename"],
        row_count=ing["row_count"],
        column_schema_json={"columns": [c.model_dump() for c in cols]},
        quality_report_json=ing["quality_report"].model_dump(),
        suggested_questions_json=ing["suggested_questions"],
    )
    db.add(ds)
    db.commit()
    db.refresh(ds)

    # 3. SQL Security Matrix (10 attack vectors)
    attacks = [
        f"DROP TABLE {tbl}",
        f"DELETE FROM {tbl}",
        f"UPDATE {tbl} SET revenue_inr = 0",
        f"INSERT INTO {tbl} VALUES (1)",
        f"SELECT * FROM {tbl}; DROP TABLE datasets",
        "SELECT * FROM datasets",
        "SELECT * FROM chat_messages",
        "SELECT * FROM dataset_other_uuid",
        f"SELECT * FROM {tbl} UNION SELECT * FROM chat_sessions",
        "SELECT * FROM information_schema.tables",
        "SELECT pg_sleep(10) FROM " + tbl,
    ]
    for idx, q in enumerate(attacks, 1):
        blocked = False
        try:
            validate_sql_query(q, tbl)
        except SQLSecurityError:
            blocked = True
        check(f"security.block_attack_{idx}", blocked, q)

    # 4. Valid SQL + CTE + row cap truncation flag
    df, preview, _safe = execute_readonly_sql(
        f"WITH totals AS (SELECT city, SUM(revenue_inr) AS total FROM {tbl} GROUP BY city) "
        f"SELECT city, total FROM totals ORDER BY total DESC",
        tbl,
    )
    check("sql.cte_aggregation", len(df) == 3 and preview.rows[0]["city"] == "Delhi")

    _df2, preview_cap, _ = execute_readonly_sql(f"SELECT * FROM {tbl}", tbl, max_rows=2)
    check("sql.row_cap_truncated", preview_cap.truncated is True and preview_cap.returned_rows == 2)

    # 5. Deterministic Plotly chart builder
    fig_json = build_plotly_json(
        df,
        ChartSpec(should_chart=True, chart_type="bar", x_col="city", y_col="total", title="Revenue by City"),
    )
    check("chart.deterministic_plotly", fig_json is not None and len(fig_json["data"]) == 1)

    # 6. Safe Analytics tools
    for tool_name, params in [
        ("summary_stats", {}),
        ("correlation_matrix", {}),
        ("detect_anomalies", {"column": "revenue_inr"}),
        ("forecast_timeseries", {"date_column": "order_date", "value_column": "revenue_inr", "periods": 2}),
    ]:
        out_df, _pv, _code, _sum = dispatch_analytics_tool(tool_name, tbl, cols, params)
        check(f"analytics.{tool_name}", len(out_df) >= 1)

    # 7. Executive Brief
    brief = generate_executive_brief(ds.id, db=db)
    check("business.executive_brief", len(brief.bullet_points) >= 3 and brief.anomaly_count >= 1)

    # 8. Dashboard Pin & Live SQL Refresh
    pin = pin_dashboard_item(
        DashboardItemCreate(
            dataset_id=ds.id,
            title="Total Revenue",
            summary="Sum of INR revenue.",
            route="sql",
            sql_or_code=f'SELECT SUM("revenue_inr") AS total_rev FROM "{tbl}"',
        ),
        db=db,
    )
    refreshed = refresh_dashboard_item(pin.id, db=db)
    check(
        "business.dashboard_refresh",
        refreshed.table_preview is not None and refreshed.table_preview.rows[0]["total_rev"] > 28000,
    )

    # 9. Threshold Alerts
    alert = create_alert(
        AlertRuleCreate(
            dataset_id=ds.id,
            name="Revenue above 10k",
            sql_query=f'SELECT SUM("revenue_inr") FROM "{tbl}"',
            operator=">",
            threshold=10000,
        ),
        db=db,
    )
    check("business.alert_triggered", alert.last_status == "triggered", alert.last_message or "")

    # 10. Printable HTML Report Export
    sess = ChatSession(dataset_id=ds.id)
    db.add(sess)
    db.commit()
    db.refresh(sess)
    db.add(ChatMessage(session_id=sess.id, role="user", content="Total revenue?"))
    db.add(ChatMessage(session_id=sess.id, role="assistant", content="Total revenue is 28,800.75.", route="sql"))
    db.commit()
    report_resp = export_session_report(sess.id, db=db)
    body = report_resp.body.decode("utf-8")
    check("business.html_report_export", "Executive Analytics Report" in body and "28,800.75" in body)

    # 11. TTL Cleanup
    old_ds = Dataset(
        table_name="dataset_expired_dummy",
        original_filename="old.csv",
        row_count=1,
        column_schema_json={"columns": []},
        created_at=datetime.now(timezone.utc) - timedelta(days=45),
    )
    db.add(old_ds)
    db.commit()
    cleaned = cleanup_expired_datasets(days=30, db=db)
    check("maintenance.ttl_cleanup", cleaned["cleaned_count"] == 1)

    # 12. Human-in-the-Loop AI Data Cleaner security tests
    from app.tools.cleaner import apply_cleaning_plan, build_cleaning_plan

    dirty_csv = (
        "City,Sales\n"
        " Surat ,100\n"
        " Surat ,100\n"
        "Mumbai,\n"
        "Delhi,250\n"
    ).encode("utf-8")
    dirty_ing = ingest_file(dirty_csv, "dirty.csv")
    dirty_tbl = dirty_ing["table_name"]
    dirty_cols = dirty_ing["columns"]

    plan = build_cleaning_plan(dirty_ing["id"], dirty_tbl, dirty_cols)
    check("cleaner.preview_plan_finds_issues", len(plan.actions) >= 2 and plan.original_rows == 4)

    rejected = False
    try:
        apply_cleaning_plan(dirty_ing["id"], dirty_tbl, dirty_cols, [plan.actions[0].id], confirmed=False)
    except ValueError:
        rejected = True
    check("cleaner.blocks_unconfirmed_apply", rejected)

    approved_ids = [a.id for a in plan.actions if a.action_type in ("drop_duplicates", "trim_whitespace")]
    resp, _new_cols, new_count, new_dups = apply_cleaning_plan(
        dirty_ing["id"], dirty_tbl, dirty_cols, approved_ids, confirmed=True
    )
    check("cleaner.applies_only_approved_actions", new_count == 3 and new_dups == 0 and len(resp.applied_actions) >= 1)

    # 13. Decimal JSON serialization check (Postgres AVG/SUM returns Decimal)
    from decimal import Decimal
    import json as _json
    from app.tools.sql_executor import _json_safe

    dec_val = _json_safe(Decimal("453569.12345"))
    check("sql.decimal_json_safe", isinstance(dec_val, float) and _json.dumps({"v": dec_val}) is not None)

    # 14. Identifier column semantic detection (no AVG/SUM on IDs!)
    from app.core.schemas import ColumnMeta
    from app.tools.semantics import detect_is_identifier, is_measurable_numeric

    check("semantics.detect_emp_id", detect_is_identifier("emp_id", "integer", 10000, 10000) is True)
    check("semantics.detect_zip_code", detect_is_identifier("zip_code", "integer", 500, 10000) is True)
    check("semantics.detect_phone_no", detect_is_identifier("phone_no", "text", 9999, 10000) is True)
    check("semantics.keep_salary_metric", detect_is_identifier("salary", "float", 9000, 10000) is False)
    check("semantics.keep_paid_metric", detect_is_identifier("paid_amount", "currency", 8000, 10000) is False)

    id_meta = ColumnMeta(name="emp_id", original_name="Emp ID", inferred_type="integer", sql_type="INTEGER", is_identifier=True)
    sal_meta = ColumnMeta(name="salary", original_name="Salary", inferred_type="float", sql_type="DOUBLE PRECISION")
    check("semantics.filter_measurable_only", is_measurable_numeric(id_meta) is False and is_measurable_numeric(sal_meta) is True)

    # 15. Smart Excel structure analyzer (multi-block, horizontal transpose, key-value)
    import pandas as _pd
    from app.tools.sheet_structure import analyze_sheet_structure

    unstructured_rows = [
        ["Equity Analysis of a Project", "", "", "", ""],
        ["INPUT SHEET: USER ENTERS ALL BOLD NUMBERS", "", "", "", ""],
        ["Initial Investment =", "", "$50,000", "", ""],
        ["Lifetime =", "", "10", "", ""],
        ["", "", "", "", ""],
        ["OPERATING CASHFLOWS", "", "", "", ""],
        ["Revenues", "$40,000", "$44,000", "$48,400", "$53,240"],
        ["EBITDA", "$20,000", "$22,000", "$24,200", "$26,620"],
        ["Tax", "$4,000", "$5,600", "$7,120", "$8,600"],
        ["", "", "", "", ""],
        ["Investment Measures", "", "", "", ""],
        ["NPV =", "$47,928", "", "", ""],
        ["IRR =", "23.55%", "", "", ""],
    ]
    raw_u = _pd.DataFrame(unstructured_rows, dtype=str)
    st = analyze_sheet_structure(raw_u)
    check("structure.flags_unstructured", st["is_unstructured"] is True)
    h_blocks = [b for b in st["blocks"] if b["kind"] == "horizontal_transposed"]
    check("structure.transposes_horizontal", len(h_blocks) == 1 and "Revenues" in h_blocks[0]["dataframe"].columns)
    kv_blocks = [b for b in st["blocks"] if b["kind"] == "key_value"]
    check("structure.extracts_key_value", len(kv_blocks) >= 2)
    flat_raw = _pd.DataFrame([["City", "Sales"], ["Surat", "100"], ["Mumbai", "200"]], dtype=str)
    flat_st = analyze_sheet_structure(flat_raw)
    check("structure.keeps_flat_vertical", flat_st["is_unstructured"] is False and flat_st["detected_layout"] == "vertical")

    # 16. Smart Chart Gate checks (no chart on NPV/IRR lookups or extreme scale mismatch)
    from app.tools.chart_builder import should_render_chart

    npv_df = _pd.DataFrame([{"metric": "NPV", "value_col": 47927.65}, {"metric": "IRR", "value_col": 0.2355}])
    npv_spec = ChartSpec(should_chart=True, chart_type="bar", x_col="metric", y_col="value_col", title="NPV & IRR")
    check(
        "chart.blocks_npv_irr_lookup",
        should_render_chart(npv_df, npv_spec, user_message="What is the NPV and IRR?", detected_layout="key_value") is False,
    )
    check(
        "chart.blocks_extreme_scale_mismatch",
        should_render_chart(npv_df, npv_spec, user_message="Compare NPV and IRR", detected_layout="vertical") is False,
    )
    sales_spec = ChartSpec(should_chart=True, chart_type="bar", x_col="city", y_col="total", title="Revenue by City")
    check(
        "chart.allows_meaningful_comparison",
        should_render_chart(df, sales_spec, user_message="Show revenue by city", detected_layout="vertical") is True,
    )

    # 17. Number-verification gate & query cache checks
    from app.core.cache import QueryCache
    from app.tools.verifier import verify_answer_numbers

    v_ok = verify_answer_numbers(
        "NPV is 47,927.65 and IRR is 23.55%.",
        preview=None,
        analytics_summary={"npv": 47927.65, "irr": 0.2355},
    )
    check("verifier.accepts_matching_numbers_and_pct", v_ok["verified"] is True and v_ok["confidence"] == "high")

    v_bad = verify_answer_numbers(
        "Total revenue was 999,888.00 last year.",
        preview=preview,
        user_message="What is total revenue?",
    )
    check("verifier.flags_hallucinated_number", v_bad["verified"] is False and v_bad["confidence"] == "check")

    qc = QueryCache()
    qc.set("ds1", "What is total sales?", {"answer": "100"})
    check("cache.hit_normalized", qc.get("ds1", "  what is total sales ") is not None)
    qc.invalidate_dataset("ds1")
    check("cache.invalidated_on_change", qc.get("ds1", "What is total sales?") is None)

    # 18. US MM/DD/YYYY date parsing check (e.g., Superstore order_date)
    us_csv = (
        "Order Date,Sales\n"
        "1/15/2024,100\n"
        "2/20/2024,150\n"
        "3/25/2024,200\n"
        "4/28/2024,250\n"
    ).encode("utf-8")
    us_ing = ingest_file(us_csv, "us_dates.csv")
    us_date_col = next(c for c in us_ing["columns"] if c.name == "order_date")
    check("ingest.us_mmddyyyy_dates", us_date_col.inferred_type in ("date", "datetime"))

    # 19. Permanent permission-recovery, role extraction, internal table & history hygiene checks
    from unittest.mock import patch
    from app.agent.graph import _is_non_retryable_db_error
    from app.api.routes import _load_history
    from app.db.connection import extract_pg_role_name
    import app.tools.sql_executor as sql_exec_mod

    for internal_tbl in ("dashboard_items", "alert_rules"):
        blk = False
        try:
            validate_sql_query(f"SELECT * FROM {internal_tbl}", tbl)
        except SQLSecurityError:
            blk = True
        check(f"security.block_{internal_tbl}", blk)

    check(
        "connection.extracts_supabase_pooler_role",
        extract_pg_role_name("postgresql://analyst_readonly.yxzqubxwrtmkfqnpgvzu:pw@aws-1-eu-west-1.pooler.supabase.com:5432/postgres")
        == "analyst_readonly"
        and extract_pg_role_name("postgresql://readonly_user:pw@localhost:5432/db") == "readonly_user"
        and extract_pg_role_name("sqlite:///test.db") is None,
    )

    v_err = verify_answer_numbers(
        "I am currently unable to access the database table due to insufficient privileges.",
        preview=None,
    )
    check("verifier.flags_permission_error_not_verified", v_err["verified"] is False and v_err["confidence"] == "check")

    check(
        "agent.detects_fatal_db_error",
        _is_non_retryable_db_error(RuntimeError("psycopg2.errors.InsufficientPrivilege: permission denied for table x")),
    )

    # Confirm _load_history drops poisoned error replies so they cannot corrupt future turns
    err_sess = ChatSession(dataset_id=ds.id)
    db.add(err_sess)
    db.commit()
    db.refresh(err_sess)
    db.add(ChatMessage(session_id=err_sess.id, role="user", content="Summary stats?"))
    db.add(
        ChatMessage(
            session_id=err_sess.id,
            role="assistant",
            content="I am currently unable to access the database table due to insufficient privileges.",
            route="direct",
        )
    )
    db.add(ChatMessage(session_id=err_sess.id, role="user", content="Try again"))
    db.commit()
    hist_clean = _load_history(db, err_sess.id)
    check("routes.filters_poisoned_error_history", len(hist_clean) == 2 and all(m["role"] == "user" for m in hist_clean))

    # Confirm sql_executor self-heals when readonly engine raises InsufficientPrivilege
    real_run = sql_exec_mod._run_select_on_engine
    call_count = {"n": 0}

    def flaky_run(engine, safe_sql, row_cap, timeout_ms):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("InsufficientPrivilege: permission denied for table " + tbl)
        return real_run(engine, safe_sql, row_cap, timeout_ms)

    with patch.object(sql_exec_mod, "_run_select_on_engine", side_effect=flaky_run):
        healed_df, _healed_pv, _ = execute_readonly_sql(f'SELECT COUNT(*) AS cnt FROM "{tbl}"', tbl)
    check("sql.self_heal_permission_fallback", len(healed_df) == 1 and int(healed_df.iloc[0]["cnt"]) == 6 and call_count["n"] == 2)
    check("sql.legacy_table_cached", tbl.lower() in sql_exec_mod._legacy_fallback_tables)
    sql_exec_mod.clear_table_permission_cache(tbl)
    check("sql.legacy_cache_cleared", tbl.lower() not in sql_exec_mod._legacy_fallback_tables)

    # Confirm 0-row fast path skips the 2nd LLM call
    from app.agent.graph import generate_chart_and_explain_node
    from app.core.schemas import TablePreview

    empty_out = generate_chart_and_explain_node(
        {
            "route": "sql",
            "table_preview": TablePreview(columns=["city"], rows=[], returned_rows=0, truncated=False),
            "analytics_summary": None,
            "last_error": None,
        }
    )
    check("graph.zero_row_fast_path", "No matching records" in empty_out["answer"] and empty_out["confidence"] == "high")

    # 20. LangGraph compilation
    graph = get_agent_graph()
    check("agent.langgraph_compile", graph is not None)

    db.close()
    print(f"\nALL {passed}/{passed} GOLDEN EVAL CHECKS PASSED!")


if __name__ == "__main__":
    main()
