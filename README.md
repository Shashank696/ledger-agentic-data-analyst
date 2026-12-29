# Ledger — Agentic Data Analyst

Ask plain-English, Gujarati, or Gujlish questions about any CSV or Excel spreadsheet and get **verified answers, interactive charts, live dashboards, smart alerts, and printable executive reports** — backed by PostgreSQL and safe read-only SQL.

![Verified Eval Checks](https://img.shields.io/badge/Golden%20Eval-52%2F52%20passed-0f766e)
![Frontend Lint](https://img.shields.io/badge/oxlint-0%20warnings%20%7C%200%20errors-059669)
![Backend](https://img.shields.io/badge/FastAPI-LangGraph-2563eb)
![Frontend](https://img.shields.io/badge/React-Vite-61dafb)

---

## Key Features

- **Smart CSV / Excel Ingestion (`backend/app/tools/ingestion.py`, `sheet_structure.py`)**
  - Supports `.csv`, `.xlsx`, and legacy `.xls` (via `python-calamine`).
  - Automatic encoding fallback (`utf-8-sig → utf-8 → cp1252 → latin-1`), smart header-row scoring, duplicate header deduplication, currency (`₹`, `$`, `€`, `£`) parsing, and dual date detection (`DD/MM/YYYY` & `MM/DD/YYYY`).
  - **Fast PostgreSQL Bulk Loading:** Streams 50,000+ rows via native `COPY FROM STDIN` (with a 64 KB buffer) and shows a live orbital progress roller with elapsed timer in the UI.
  - **Unstructured Excel Model Parser:** Detects multi-section Excel sheets, **transposes horizontal/row-oriented tables** (e.g., *Operating Cashflows* across years), and extracts **key–value boxes** (e.g., *NPV*, *IRR*) into clean `section | metric | value` lookup tables.
- **Security-First SQL & Analytics Engine**
  - **Dual PostgreSQL Roles:** Separate `INGEST_DB_URL` (write) and `READONLY_DB_URL` (SELECT-only) — see [`backend/sql/roles_setup.sql`](backend/sql/roles_setup.sql).
  - **Table-Scoped SQL Validator (`sql_executor.py`):** Supports `sqlglot` AST parsing (with strict regex fallback) — blocks `DROP`, `DELETE`, `UPDATE`, `INSERT`, stacked `;`, system catalogs, and cross-dataset reads.
  - **Safe Parameterized Analytics Tools (`analytics.py`):** `summary_stats`, `correlation_matrix`, `detect_anomalies` (IQR), and `forecast_timeseries` — **zero arbitrary `exec()`**.
  - **Identifier Protection (`semantics.py`):** Automatically detects ID-like columns (`emp_id`, `zip_code`, `phone_no`, sequential integers, fixed-length codes) and prevents nonsensical `AVG`/`SUM` calculations — plus a visible **`ID`** badge and manual toggle in the sidebar.
- **Zero-Hallucination Trust Layer**
  - **Deterministic Plotly Charts (`chart_builder.py`):** LLM outputs a tiny `ChartSpec`; Python builds the chart from real DataFrame rows. Includes a **Smart Chart Gate** that suppresses unnecessary or misleading charts (e.g., simple lookups and `> 100×` mixed-unit scales like NPV vs. IRR).
  - **Number-Verification Gate (`verifier.py`):** Cross-checks numeric claims in the plain-English answer against executed query rows and displays a subtle **`Verified`**, **`Partial`**, or **`Double-check`** badge.
  - **Human-in-the-Loop Data Cleaner (`cleaner.py`):** Always previews a read-only cleaning plan first and requires explicit human approval (`confirmed=true`) before modifying private data.
- **Multilingual Voice Input (English + Gujarati + Gujlish)**
  - Inline 3D pulsing sound-wave recorder right inside the query bar (no popup modal).
  - Powered by **Gemini Native Audio** (strong on Gujarati & Gujlish code-switching) with automatic fallback to **Groq `whisper-large-v3`**.
- **Business Workspace & Speed**
  - **Executive Brief**, **Pin to Live Dashboard** (SQL auto-refresh), **Plain-English Smart Alerts** (with optional webhook + daily GitHub Actions cron), **Printable PDF/HTML Report Export**, and **CSV Export**.
  - **In-memory Query Cache (`cache.py`)** for instant repeat answers (`< 50ms`), **parallel frontend loading + dataset caching**, **optimistic instant delete**, and **Light / Dark theme toggle**.
- **Non-Technical Friendly UI**
  - Uses everyday business language (`Your columns`, `Ask & Explore`, `Data lookup`, `Deep analysis`, `number`, `money`, `Details`) with syntax-highlighted SQL tucked neatly behind **`Details`**.

---

## Architecture

```text
React + Vite Frontend (frontend/frontend)
   │  SSE live status stream • inline 3D voice • Plotly drill-down
   ▼
FastAPI Backend (backend/app)
   ├── /upload & /upload/inspect  → Pandas Cleaner + Structure Analyzer → PostgreSQL (Write Role)
   ├── /transcribe                → Gemini Native Audio → Fallback: Groq whisper-large-v3
   ├── /chat & /chat/stream       → QueryCache → LangGraph Agent
   │                                  ├── load_context (schema + top values + ID flags)
   │                                  ├── plan_and_route (SQL | Analytics | Direct)
   │                                  ├── execute_tool (Read-Only Role, row cap, timeout)
   │                                  └── generate_chart_and_explain + Number Verifier
   ├── /dashboard & /alerts       → Live KPI cards & threshold alerts (webhook + cron)
   └── /datasets/{id}/clean/*     → Human-in-the-loop Data Cleaner (preview → approve → apply)
```

---

## Local Setup

### 1. Backend
```powershell
cd backend
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# Fill in DATABASE_URL (or INGEST_DB_URL + READONLY_DB_URL), GEMINI_API_KEY, and optional GROQ_API_KEY
uvicorn app.main:app --reload --port 8000
```
Health check: `http://localhost:8000/health`

### 2. Frontend
```powershell
cd frontend\frontend
npm install
npm run dev
```
Open `http://localhost:5173`.

---

## Automated Verification

```powershell
# Run 52-check Golden Evaluation Suite
.\backend\venv\Scripts\python.exe backend\tests\eval_suite.py

# Run Frontend Linter & Production Build
npm --prefix frontend\frontend run lint
npm --prefix frontend\frontend run build
```

Current verified results:
- **Golden Eval Suite:** `52 / 52 passed`
- **Frontend Linter (`oxlint`):** `0 warnings, 0 errors`
- **Frontend Production Build:** Clean `vite build`

---

## Free-Tier Deployment

1. **Dual PostgreSQL Roles:** Run [`backend/sql/roles_setup.sql`](backend/sql/roles_setup.sql) in your Supabase or Neon SQL Editor (use the **Session Pooler** URL for IPv4 networks), then set `INGEST_DB_URL` and `READONLY_DB_URL` separately.
2. **Backend (Render):** Deploy with [`render.yaml`](render.yaml) (or [`backend/Dockerfile`](backend/Dockerfile)) and set `INGEST_DB_URL`, `READONLY_DB_URL`, `GEMINI_API_KEY`, `GROQ_API_KEY`, and `ALLOWED_ORIGINS`.
3. **Frontend (Vercel):** Deploy `frontend/frontend` (includes [`vercel.json`](frontend/frontend/vercel.json)) and set `VITE_API_URL` to your Render backend URL.
4. **Scheduled Alert Checks (GitHub Actions):** [`.github/workflows/alerts-cron.yml`](.github/workflows/alerts-cron.yml) runs `backend/scripts/run_alerts_cron.py` daily at 08:00 UTC. Add `INGEST_DB_URL` and `READONLY_DB_URL` as GitHub repository secrets.
5. **Storage Cleanup:** Call `POST /maintenance/cleanup?days=30` periodically to stay safely under Supabase's 500 MB free-tier cap.
