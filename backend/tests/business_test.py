"""End-to-end test for Dashboard, Threshold Alerts, Executive Brief, and Report Export."""

import os
import sys
import tempfile

tmp_dir = tempfile.mkdtemp(prefix="ada_biz_")
db_path = os.path.join(tmp_dir, "biz.db")
os.environ["INGEST_DB_URL"] = f"sqlite:///{db_path}"
os.environ["READONLY_DB_URL"] = f"sqlite:///{db_path}"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient

from app.db.models import ChatMessage, ChatSession, init_db
from app.db.connection import create_write_session
from app.main import app


def main():
    init_db()
    client = TestClient(app)

    csv_bytes = (
        b"City,Sales\n"
        b"Surat,100\n"
        b"Mumbai,250\n"
        b"Delhi,50\n"
        b"Surat,150\n"
        b"Pune,400\n"
    )
    r = client.post("/upload", files={"file": ("sales.csv", csv_bytes, "text/csv")})
    assert r.status_code == 200, r.text
    ds = r.json()
    ds_id = ds["id"]
    tbl = ds["table_name"]
    print(f"[OK] Uploaded dataset {tbl}")

    # 1. Executive Brief
    b = client.post(f"/datasets/{ds_id}/brief")
    assert b.status_code == 200, b.text
    brief = b.json()
    assert len(brief["bullet_points"]) >= 2
    print(f"[OK] Executive Brief passed ({len(brief['key_metrics'])} metrics, {len(brief['bullet_points'])} bullets)")

    # 2. Pin & Refresh Dashboard Card
    sql_total = f'SELECT SUM("sales") AS total_sales FROM "{tbl}"'
    pin = client.post(
        "/dashboard",
        json={
            "dataset_id": ds_id,
            "title": "Total Sales",
            "summary": "Sum of all sales.",
            "route": "sql",
            "sql_or_code": sql_total,
        },
    )
    assert pin.status_code == 200, pin.text
    item_id = pin.json()["id"]

    ref = client.post(f"/dashboard/{item_id}/refresh")
    assert ref.status_code == 200, ref.text
    assert ref.json()["table_preview"]["rows"][0]["total_sales"] == 950
    print("[OK] Dashboard pin & live SQL refresh passed (total_sales=950)")

    # 3. Threshold Alert Rule (should trigger: 950 < 1000)
    alert = client.post(
        "/alerts",
        json={
            "dataset_id": ds_id,
            "name": "Sales below target",
            "sql_query": sql_total,
            "operator": "<",
            "threshold": 1000,
        },
    )
    assert alert.status_code == 200, alert.text
    assert alert.json()["last_status"] == "triggered", alert.json()
    print(f"[OK] Threshold Alert triggered correctly: {alert.json()['last_message']}")

    # 4. Printable HTML Report Export
    db = create_write_session()
    sess = ChatSession(dataset_id=ds_id)
    db.add(sess)
    db.commit()
    db.refresh(sess)
    db.add(ChatMessage(session_id=sess.id, role="user", content="What is total sales?"))
    db.add(ChatMessage(session_id=sess.id, role="assistant", content="Total sales is 950.", route="sql", sql_or_code=sql_total))
    db.commit()
    sess_id = sess.id
    db.close()

    rep = client.get(f"/sessions/{sess_id}/report")
    assert rep.status_code == 200, rep.text
    assert "Executive Analytics Report" in rep.text and "Total sales is 950." in rep.text
    print("[OK] Printable HTML Executive Report export passed")


if __name__ == "__main__":
    main()
