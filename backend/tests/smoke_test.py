"""Offline smoke tests verifying ingestion, SQL security, analytics, charts, and LangGraph compilation."""

import os
import sys
import tempfile

# Point to a temporary SQLite DB before importing app modules
tmp_dir = tempfile.mkdtemp(prefix="ada_test_")
db_path = os.path.join(tmp_dir, "test.db")
os.environ["INGEST_DB_URL"] = f"sqlite:///{db_path}"
os.environ["READONLY_DB_URL"] = f"sqlite:///{db_path}"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.agent.graph import get_agent_graph
from app.core.schemas import ChartSpec
from app.db.models import init_db
from app.tools.analytics import dispatch_analytics_tool
from app.tools.chart_builder import build_plotly_json
from app.tools.ingestion import ingest_file
from app.tools.sql_executor import SQLSecurityError, execute_readonly_sql, validate_sql_query


def main():
    init_db()
    print("[OK] Database tables initialized")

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

    result = ingest_file(messy_csv, "sales_messy.csv")
    table = result["table_name"]
    cols = result["columns"]
    assert result["row_count"] == 6, f"Expected 6 rows, got {result['row_count']}"
    assert result["quality_report"].header_row_index == 2
    col_names = [c.name for c in cols]
    assert "revenue_inr" in col_names and "revenue_inr_2" in col_names
    rev_col = next(c for c in cols if c.name == "revenue_inr")
    assert rev_col.inferred_type == "currency" and rev_col.currency_symbol == "₹"
    city_col = next(c for c in cols if c.name == "city")
    assert "Surat" in city_col.top_values
    print(f"[OK] Ingestion passed: table={table}, cols={col_names}")

    # SQL security checks
    bad_queries = [
        f"DROP TABLE {table}",
        f"SELECT * FROM {table}; DROP TABLE datasets",
        "SELECT * FROM datasets",
        "SELECT * FROM dataset_other_uuid",
        f"SELECT * FROM {table} UNION SELECT * FROM chat_messages",
        "SELECT * FROM information_schema.tables",
    ]
    for q in bad_queries:
        try:
            validate_sql_query(q, table)
            raise AssertionError(f"Security validator FAILED to block: {q}")
        except SQLSecurityError:
            pass
    print(f"[OK] SQL security blocked all {len(bad_queries)} malicious queries")

    # Valid SQL + CTE
    cte_sql = (
        f"WITH city_totals AS (SELECT city, SUM(revenue_inr) AS total_rev FROM {table} GROUP BY city) "
        f"SELECT city, total_rev FROM city_totals ORDER BY total_rev DESC"
    )
    df, preview, safe_sql = execute_readonly_sql(cte_sql, table)
    assert len(df) == 3
    assert preview.returned_rows == 3
    print(f"[OK] Valid CTE query returned {len(df)} rows: {preview.rows}")

    # Deterministic Plotly JSON
    plotly_json = build_plotly_json(
        df,
        ChartSpec(should_chart=True, chart_type="bar", x_col="city", y_col="total_rev", title="Revenue by City"),
    )
    assert plotly_json and len(plotly_json["data"]) == 1
    print("[OK] Plotly JSON generated deterministically")

    # Analytics tools
    for tool_name, params in [
        ("summary_stats", {}),
        ("correlation_matrix", {}),
        ("detect_anomalies", {"column": "revenue_inr"}),
        ("forecast_timeseries", {"date_column": "order_date", "value_column": "revenue_inr", "periods": 2}),
    ]:
        out_df, _pv, _code, summary = dispatch_analytics_tool(tool_name, table, cols, params)
        assert len(out_df) >= 1, f"{tool_name} returned empty df"
        print(f"[OK] Analytics tool '{tool_name}' passed ({len(out_df)} rows, keys={list(summary.keys())})")

    # LangGraph compilation
    graph = get_agent_graph()
    assert graph is not None
    print("[OK] LangGraph workflow compiled cleanly")


if __name__ == "__main__":
    main()
