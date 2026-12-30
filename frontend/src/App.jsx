import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import AlertsView from "./components/AlertsView";
import DashboardView from "./components/DashboardView";
import DataCleanerModal from "./components/DataCleanerModal";
import DataTable from "./components/DataTable";
import {
  IconBell,
  IconChart,
  IconChat,
  IconCheck,
  IconCode,
  IconCopy,
  IconDashboard,
  IconDownload,
  IconMic,
  IconMoon,
  IconPin,
  IconSend,
  IconShield,
  IconSparkle,
  IconSplit,
  IconSun,
  IconTable,
  IconUpload,
  IconX,
} from "./components/Icons";
import PlotlyChart from "./components/PlotlyChart";
import Sidebar from "./components/Sidebar";
import UploadProgress from "./components/UploadProgress";
import {
  applyCleanPlan,
  checkHealth,
  createAlert,
  createAlertFromText,
  deleteAlert,
  deleteDashboardItem,
  deleteDataset,
  fetchAlerts,
  fetchDashboard,
  fetchDataset,
  fetchDatasets,
  fetchExcelSheets,
  fetchSessionHistory,
  generateExecutiveBrief,
  getReportUrl,
  inspectUploadStructure,
  pinDashboardItem,
  previewCleanPlan,
  refreshDashboardItem,
  runAlert,
  runAllAlerts,
  streamChat,
  toggleColumnIdentifier,
  transcribeAudio,
  uploadDataset,
} from "./services/api";

const SQL_KEYWORDS = new Set([
  "SELECT", "FROM", "WHERE", "GROUP", "BY", "ORDER", "ASC", "DESC", "LIMIT",
  "OFFSET", "WITH", "AS", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "ON",
  "AND", "OR", "NOT", "NULL", "IS", "IN", "ILIKE", "LIKE", "BETWEEN", "CASE",
  "WHEN", "THEN", "ELSE", "END", "SUM", "AVG", "COUNT", "MIN", "MAX", "ROUND",
  "NULLIF", "DISTINCT", "HAVING", "CAST", "COALESCE", "LOWER", "UPPER",
]);

function highlightSql(code) {
  if (!code) return null;
  return code.split("\n").map((line, lineIdx) => {
    if (line.trim().startsWith("--")) {
      return (
        <Fragment key={lineIdx}>
          <span className="sql-comment">{line}</span>
          {"\n"}
        </Fragment>
      );
    }
    const tokens = line.split(/(\s+|[,();]|'[^']*')/);
    return (
      <Fragment key={lineIdx}>
        {tokens.map((tok, i) => {
          if (!tok) return null;
          if (tok.startsWith("'") && tok.endsWith("'")) {
            return <span key={i} className="sql-str">{tok}</span>;
          }
          if (SQL_KEYWORDS.has(tok.toUpperCase())) {
            return <span key={i} className="sql-kw">{tok}</span>;
          }
          if (/^\d+(\.\d+)?$/.test(tok)) {
            return <span key={i} className="sql-num">{tok}</span>;
          }
          return <Fragment key={i}>{tok}</Fragment>;
        })}
        {"\n"}
      </Fragment>
    );
  });
}

function DatasetOverviewStrip({ dataset, onOpenCleaner }) {
  const stats = useMemo(() => {
    const cols = dataset.columns || [];
    const totalCols = cols.length || 1;
    const avgNullPct = cols.reduce((acc, c) => acc + (c.null_pct || 0), 0) / totalCols;
    const dupPenalty = Math.min(15, ((dataset.quality_report?.duplicate_rows || 0) / Math.max(dataset.row_count, 1)) * 100);
    const qualityScore = Math.max(0, Math.round(100 - avgNullPct - dupPenalty));

    const numeric = cols.filter((c) => ["integer", "float", "currency"].includes(c.inferred_type)).length;
    const temporal = cols.filter((c) => ["date", "datetime"].includes(c.inferred_type)).length;
    const text = cols.filter((c) => c.inferred_type === "text" || c.inferred_type === "boolean").length;
    return { qualityScore, numeric, temporal, text, totalCols: cols.length };
  }, [dataset]);

  const radius = 19;
  const circ = 2 * Math.PI * radius;
  const dashOffset = circ * (1 - stats.qualityScore / 100);
  const ringColor = stats.qualityScore >= 90 ? "#059669" : stats.qualityScore >= 70 ? "#d97706" : "#be123c";

  return (
    <div className="overview-strip">
      <div className="health-ring-wrap">
        <svg width="48" height="48" viewBox="0 0 48 48" aria-label={`Data quality ${stats.qualityScore}%`}>
          <circle cx="24" cy="24" r={radius} fill="none" stroke="var(--rule)" strokeWidth="4.5" />
          <circle
            cx="24"
            cy="24"
            r={radius}
            fill="none"
            stroke={ringColor}
            strokeWidth="4.5"
            strokeLinecap="round"
            strokeDasharray={circ}
            strokeDashoffset={dashOffset}
            transform="rotate(-90 24 24)"
          />
          <text
            x="24"
            y="28"
            textAnchor="middle"
            fontSize="11"
            fontWeight="700"
            fill="var(--ink)"
          >
            {stats.qualityScore}
          </text>
        </svg>
        <div className="health-ring-label">
          <strong>Quality score</strong>
          <span>{dataset.quality_report?.duplicate_rows || 0} duplicates</span>
        </div>
      </div>

      <div className="overview-stats">
        <div className="ov-stat">
          <strong>{dataset.row_count.toLocaleString()}</strong>
          <span>Total rows</span>
        </div>
        <div className="ov-stat">
          <strong>{stats.totalCols}</strong>
          <span>Columns</span>
        </div>
        <div className="ov-stat">
          <strong>
            {String(dataset.quality_report?.detected_encoding || "").includes("excel")
              ? "Excel file"
              : "Spreadsheet"}
          </strong>
          <span>File type</span>
        </div>
      </div>

      <div className="type-bar-wrap">
        <div className="type-bar" role="img" aria-label="Column type distribution">
          {stats.numeric > 0 && (
            <div style={{ width: `${(stats.numeric / stats.totalCols) * 100}%`, background: "#0f766e" }} />
          )}
          {stats.text > 0 && (
            <div style={{ width: `${(stats.text / stats.totalCols) * 100}%`, background: "#2563eb" }} />
          )}
          {stats.temporal > 0 && (
            <div style={{ width: `${(stats.temporal / stats.totalCols) * 100}%`, background: "#7c3aed" }} />
          )}
        </div>
        <div className="type-legend">
          <span><i className="legend-dot" style={{ background: "#0f766e" }} />{stats.numeric} numeric</span>
          <span><i className="legend-dot" style={{ background: "#2563eb" }} />{stats.text} text</span>
          {stats.temporal > 0 && (
            <span><i className="legend-dot" style={{ background: "#7c3aed" }} />{stats.temporal} date</span>
          )}
        </div>
        {onOpenCleaner && (
          <button
            type="button"
            className="btn-ghost small"
            style={{ marginTop: 4, alignSelf: "flex-end" }}
            onClick={onOpenCleaner}
          >
            <IconShield size={13} />
            Clean data
          </button>
        )}
      </div>
    </div>
  );
}

const FRIENDLY_ROUTE = {
  sql: "Data lookup",
  analytics: "Deep analysis",
  direct: "Quick reply",
};

function NotebookCell({ msg, isPinned, onPin, onDrillDown, onToast }) {
  const hasChart = Boolean(msg.plotly_json);
  const hasTable = Boolean(msg.table_preview?.rows?.length);
  const hasSql = Boolean(msg.sql_or_code);

  const defaultMode = hasChart && hasTable ? "split" : hasChart ? "chart" : hasTable ? "table" : "none";
  const [viewMode, setViewMode] = useState(defaultMode);
  const [showSql, setShowSql] = useState(false);
  const [copied, setCopied] = useState(false);

  async function handleCopySql() {
    try {
      await navigator.clipboard.writeText(msg.sql_or_code);
      setCopied(true);
      onToast("SQL copied to clipboard");
      setTimeout(() => setCopied(false), 1600);
    } catch {
      onToast("Clipboard unavailable", "error");
    }
  }

  return (
    <div className={`notebook-cell route-${msg.route || "direct"}`}>
      <div className="cell-head">
        <div className="cell-meta">
          <span className={`route-pill ${msg.route || "direct"}`}>
            {FRIENDLY_ROUTE[msg.route] || "Answer"}
          </span>
          {msg.confidence === "high" && (
            <span className="trust-pill high" title={msg.verification_note || "Numbers checked against your data"}>
              <IconCheck size={11} />
              Verified
            </span>
          )}
          {msg.confidence === "medium" && (
            <span className="trust-pill medium" title={msg.verification_note || "Partial result"}>
              Partial
            </span>
          )}
          {msg.confidence === "check" && (
            <span className="trust-pill check" title={msg.verification_note || "Click Details to double-check"}>
              Double-check
            </span>
          )}
          {msg.cached && <span className="trust-pill cached">Instant</span>}
          {msg.latency_ms ? <span>{(msg.latency_ms / 1000).toFixed(1)}s</span> : null}
        </div>
        <div className="cell-controls">
          {hasChart && hasTable && (
            <button
              type="button"
              className={`btn-ghost small ${viewMode === "split" ? "active-toggle" : ""}`}
              onClick={() => setViewMode("split")}
              title="Show chart and table side by side"
            >
              <IconSplit size={13} />
              Split
            </button>
          )}
          {hasChart && (
            <button
              type="button"
              className={`btn-ghost small ${viewMode === "chart" ? "active-toggle" : ""}`}
              onClick={() => setViewMode("chart")}
            >
              <IconChart size={13} />
              Chart
            </button>
          )}
          {hasTable && (
            <button
              type="button"
              className={`btn-ghost small ${viewMode === "table" ? "active-toggle" : ""}`}
              onClick={() => setViewMode("table")}
            >
              <IconTable size={13} />
              Table
            </button>
          )}
          {hasSql && (
            <button
              type="button"
              className={`btn-ghost small ${showSql ? "active-toggle" : ""}`}
              onClick={() => setShowSql((v) => !v)}
            >
              <IconCode size={13} />
              Details
            </button>
          )}
          <button
            type="button"
            className="btn-ghost small"
            disabled={isPinned}
            onClick={() => onPin(msg)}
          >
            {isPinned ? <IconCheck size={13} /> : <IconPin size={13} />}
            {isPinned ? "Pinned" : "Pin"}
          </button>
        </div>
      </div>

      <div className="cell-body">
        <div className="message-text">{msg.content}</div>
        {msg.warning && <div className="inline-warning">{msg.warning}</div>}

        {viewMode === "split" && hasChart && hasTable && (
          <div className="cell-split">
            <PlotlyChart spec={msg.plotly_json} onPointClick={onDrillDown} />
            <DataTable preview={msg.table_preview} compact />
          </div>
        )}
        {viewMode === "chart" && hasChart && (
          <PlotlyChart spec={msg.plotly_json} onPointClick={onDrillDown} />
        )}
        {viewMode === "table" && hasTable && <DataTable preview={msg.table_preview} />}

        {showSql && hasSql && (
          <div className="sql-panel">
            <div className="sql-panel-head">
              <span>How this answer was calculated</span>
              <button type="button" className="sql-copy-btn" onClick={handleCopySql}>
                {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
            <pre>
              <code>{highlightSql(msg.sql_or_code)}</code>
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}

const PIPELINE_STAGES = [
  { key: "load_context", label: "Reading columns" },
  { key: "plan_and_route", label: "Understanding question" },
  { key: "execute_tool", label: "Finding numbers" },
  { key: "generate_chart_and_explain", label: "Writing answer" },
];

function PipelineStepper({ currentNode, statusText }) {
  const activeIdx = Math.max(0, PIPELINE_STAGES.findIndex((s) => s.key === currentNode));
  return (
    <div className="pipeline-card">
      <div className="pipeline-steps">
        {PIPELINE_STAGES.map((stage, idx) => {
          const state = idx < activeIdx ? "done" : idx === activeIdx ? "active" : "";
          return (
            <span key={stage.key} className={`pipe-step ${state}`}>
              {state === "done" ? <IconCheck size={12} /> : state === "active" ? <span className="spinner" /> : null}
              {stage.label}
            </span>
          );
        })}
      </div>
      <div className="pipeline-status">{statusText || "Running analysis..."}</div>
    </div>
  );
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [datasets, setDatasets] = useState([]);
  const [activeDataset, setActiveDataset] = useState(null);
  const [activeTab, setActiveTab] = useState("chat");
  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [dashboardItems, setDashboardItems] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [brief, setBrief] = useState(null);
  const [briefLoading, setBriefLoading] = useState(false);
  const [pinnedIds, setPinnedIds] = useState({});
  const [input, setInput] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadMeta, setUploadMeta] = useState(null);
  const [uploadError, setUploadError] = useState(null);
  const [sending, setSending] = useState(false);
  const [activeNode, setActiveNode] = useState("load_context");
  const [statusText, setStatusText] = useState("");
  const [chatError, setChatError] = useState(null);
  const [globalDrag, setGlobalDrag] = useState(false);
  const [toasts, setToasts] = useState([]);
  const [darkMode, setDarkMode] = useState(() => localStorage.getItem("ledger_theme") === "dark");
  const [cleanerOpen, setCleanerOpen] = useState(false);
  const [cleanerPlan, setCleanerPlan] = useState(null);
  const [cleanerLoading, setCleanerLoading] = useState(false);
  const [cleanerApplying, setCleanerApplying] = useState(false);
  const [cleanerError, setCleanerError] = useState(null);
  const [listening, setListening] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [voiceSeconds, setVoiceSeconds] = useState(0);
  const [voiceLevels, setVoiceLevels] = useState(() => Array(14).fill(0.2));
  const endRef = useRef(null);
  const composerRef = useRef(null);
  const datasetCacheRef = useRef({});
  const mediaRecorderRef = useRef(null);
  const audioStreamRef = useRef(null);
  const audioCtxRef = useRef(null);
  const audioRafRef = useRef(null);
  const voiceTimerRef = useRef(null);
  const audioChunksRef = useRef([]);
  const peakLevelRef = useRef(0);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", darkMode ? "dark" : "light");
    localStorage.setItem("ledger_theme", darkMode ? "dark" : "light");
  }, [darkMode]);

  function addToast(text, kind = "ok") {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev, { id, text, kind }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), 2600);
  }

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending, statusText]);

  useEffect(() => {
    function onKeyDown(e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setActiveTab("chat");
        composerRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    let cancelled = false;
    let retryTimer = null;

    async function init(attempt = 1) {
      try {
        const h = await checkHealth();
        if (cancelled) return;
        setHealth(h);
        const list = await fetchDatasets();
        if (cancelled) return;
        setDatasets(list);
        if (list.length > 0) {
          await handleSelectDataset(list[0].id);
        }
      } catch (err) {
        if (cancelled) return;
        // Gently retry while a sleeping free-tier server wakes up (up to 6 tries)
        if (attempt < 6) {
          setHealth({ status: "waking", error: err.message });
          retryTimer = setTimeout(() => init(attempt + 1), 5000);
        } else {
          setHealth({ status: "offline", error: err.message });
        }
      }
    }

    init();
    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, []);

  async function handleSelectDataset(datasetId, { forceRefresh = false } = {}) {
    setBrief(null);
    setChatError(null);
    setPinnedIds({});

    // Instant switch from in-memory client cache when already visited
    const cached = !forceRefresh ? datasetCacheRef.current[datasetId] : null;
    if (cached) {
      setActiveDataset(cached.dataset);
      setSessionId(cached.sessionId);
      setMessages(cached.messages);
      setDashboardItems(cached.dashboard);
      setAlerts(cached.alerts);
      return;
    }

    const savedSession = localStorage.getItem(`ada_session_${datasetId}`);
    try {
      // Fetch dataset metadata, chat history, dashboard, and alerts in PARALLEL
      const [ds, hist, dash, alertList] = await Promise.all([
        fetchDataset(datasetId),
        savedSession ? fetchSessionHistory(savedSession).catch(() => null) : Promise.resolve(null),
        fetchDashboard(datasetId).catch(() => []),
        fetchAlerts(datasetId).catch(() => []),
      ]);

      const nextMessages = hist
        ? hist.messages.map((m) => ({
            id: m.id,
            role: m.role,
            content: m.content,
            route: m.route,
            sql_or_code: m.sql_or_code,
            table_preview: m.table_preview,
            plotly_json: m.plotly_json,
          }))
        : [];
      const nextSessionId = hist ? hist.session_id : null;
      if (savedSession && !hist) {
        localStorage.removeItem(`ada_session_${datasetId}`);
      }

      setActiveDataset(ds);
      setSessionId(nextSessionId);
      setMessages(nextMessages);
      setDashboardItems(dash);
      setAlerts(alertList);
      datasetCacheRef.current[datasetId] = {
        dataset: ds,
        sessionId: nextSessionId,
        messages: nextMessages,
        dashboard: dash,
        alerts: alertList,
      };
    } catch (err) {
      setChatError(err.message);
    }
  }

  async function handleUploadFile(file, sheetName, blockId = null) {
    setUploading(true);
    setUploadMeta({
      name: file?.name || "dataset",
      sizeMb: file?.size ? (file.size / (1024 * 1024)).toFixed(2) : null,
    });
    setUploadError(null);
    try {
      const ds = await uploadDataset(file, sheetName, blockId);
      setDatasets((prev) => [
        {
          id: ds.id,
          table_name: ds.table_name,
          original_filename: ds.original_filename,
          row_count: ds.row_count,
          column_count: ds.columns.length,
          created_at: ds.created_at,
        },
        ...prev,
      ]);
      setActiveDataset(ds);
      setActiveTab("chat");
      setSessionId(null);
      setMessages([]);
      setBrief(null);
      setDashboardItems([]);
      setAlerts([]);
      addToast(`Imported ${ds.original_filename}`);
    } catch (err) {
      setUploadError(err.message);
      addToast("Upload failed", "error");
    } finally {
      setUploading(false);
      setUploadMeta(null);
    }
  }

  async function handleDeleteDataset(datasetId) {
    const prevDatasets = datasets;
    const prevActive = activeDataset;
    const prevSession = sessionId;
    const prevMessages = messages;
    const prevBrief = brief;
    const prevDash = dashboardItems;
    const prevAlerts = alerts;

    setDatasets((prev) => prev.filter((d) => d.id !== datasetId));
    delete datasetCacheRef.current[datasetId];
    localStorage.removeItem(`ada_session_${datasetId}`);
    if (activeDataset?.id === datasetId) {
      setActiveDataset(null);
      setSessionId(null);
      setMessages([]);
      setBrief(null);
      setDashboardItems([]);
      setAlerts([]);
    }
    addToast("Dataset removed");

    try {
      await deleteDataset(datasetId);
    } catch (err) {
      setDatasets(prevDatasets);
      if (prevActive?.id === datasetId) {
        setActiveDataset(prevActive);
        setSessionId(prevSession);
        setMessages(prevMessages);
        setBrief(prevBrief);
        setDashboardItems(prevDash);
        setAlerts(prevAlerts);
      }
      setChatError(`Could not delete dataset: ${err.message}`);
      addToast("Failed to delete dataset", "error");
    }
  }

  async function handleSend(textOverride = null) {
    const prompt = (textOverride ?? input).trim();
    if (!prompt || !activeDataset || sending) return;

    setActiveTab("chat");
    setInput("");
    setChatError(null);
    setSending(true);
    setActiveNode("load_context");
    setStatusText("Loading schema and conversation context...");
    setMessages((prev) => [
      ...prev,
      { id: `u_${Date.now()}`, role: "user", content: prompt },
    ]);

    try {
      const resp = await streamChat({
        datasetId: activeDataset.id,
        sessionId,
        message: prompt,
        onStatus: (evt) => {
          setActiveNode(evt.node || "execute_tool");
          const retryNote = evt.retries > 0 ? ` (retry ${evt.retries})` : "";
          setStatusText(`${evt.message}${retryNote}`);
        },
      });

      setSessionId(resp.session_id);
      localStorage.setItem(`ada_session_${activeDataset.id}`, resp.session_id);
      setMessages((prev) => {
        const next = [
          ...prev,
          {
            id: `a_${Date.now()}`,
            role: "assistant",
            content: resp.answer,
            route: resp.route,
            sql_or_code: resp.sql_or_code,
            table_preview: resp.table_preview,
            plotly_json: resp.plotly_json,
            retries: resp.retries,
            latency_ms: resp.latency_ms,
            warning: resp.warning,
            confidence: resp.confidence,
            verification_note: resp.verification_note,
            cached: resp.cached,
          },
        ];
        if (datasetCacheRef.current[activeDataset.id]) {
          datasetCacheRef.current[activeDataset.id].sessionId = resp.session_id;
          datasetCacheRef.current[activeDataset.id].messages = next;
        }
        return next;
      });
    } catch (err) {
      setChatError(err.message);
    } finally {
      setSending(false);
      setStatusText("");
    }
  }

  function handleAskColumn(prompt) {
    setActiveTab("chat");
    setInput(prompt);
    composerRef.current?.focus();
    addToast("Prompt loaded into query bar");
  }

  async function handleToggleIdentifier(columnName, nextIsId) {
    if (!activeDataset) return;
    setActiveDataset((prev) => ({
      ...prev,
      columns: prev.columns.map((c) =>
        c.name === columnName ? { ...c, is_identifier: nextIsId } : c
      ),
    }));
    try {
      await toggleColumnIdentifier(activeDataset.id, columnName, nextIsId);
      addToast(nextIsId ? `${columnName} marked as ID` : `${columnName} treated as metric`);
    } catch (err) {
      setChatError(err.message);
    }
  }

  function handleNewChat() {
    if (activeDataset) {
      localStorage.removeItem(`ada_session_${activeDataset.id}`);
    }
    setSessionId(null);
    setMessages([]);
    setBrief(null);
    setChatError(null);
  }

  async function handleGenerateBrief() {
    if (!activeDataset || briefLoading) return;
    setBriefLoading(true);
    setChatError(null);
    try {
      const data = await generateExecutiveBrief(activeDataset.id);
      setBrief(data);
      setActiveTab("chat");
      addToast("Executive brief ready");
    } catch (err) {
      setChatError(err.message);
    } finally {
      setBriefLoading(false);
    }
  }

  async function handlePinMessage(msg) {
    if (!activeDataset) return;
    try {
      const title = msg.content.split(".")[0].slice(0, 72) || "Pinned insight";
      const created = await pinDashboardItem({
        dataset_id: activeDataset.id,
        title,
        summary: msg.content,
        route: msg.route || "sql",
        sql_or_code: msg.sql_or_code || null,
        table_preview: msg.table_preview || null,
        plotly_json: msg.plotly_json || null,
      });
      setDashboardItems((prev) => [created, ...prev]);
      setPinnedIds((prev) => ({ ...prev, [msg.id]: true }));
      addToast("Pinned to Dashboard");
    } catch (err) {
      setChatError(err.message);
    }
  }

  async function handleRefreshDashboard(itemId) {
    try {
      const updated = await refreshDashboardItem(itemId);
      setDashboardItems((prev) => prev.map((it) => (it.id === itemId ? updated : it)));
      addToast("Card refreshed");
    } catch (err) {
      setChatError(err.message);
    }
  }

  async function handleDeleteDashboard(itemId) {
    await deleteDashboardItem(itemId);
    setDashboardItems((prev) => prev.filter((it) => it.id !== itemId));
    addToast("Removed from Dashboard");
  }

  async function handleCreateAlert(payload) {
    const created = await createAlert(payload);
    setAlerts((prev) => [created, ...prev]);
    addToast("Alert rule saved");
  }

  async function handleRunAlert(ruleId) {
    const updated = await runAlert(ruleId);
    setAlerts((prev) => prev.map((r) => (r.id === ruleId ? updated : r)));
    addToast(`Alert status: ${updated.last_status}`);
  }

  async function handleRunAllAlerts() {
    if (!activeDataset) return;
    const updated = await runAllAlerts(activeDataset.id);
    setAlerts(updated);
    addToast(`Checked ${updated.length} rule(s)`);
  }

  async function handleDeleteAlert(ruleId) {
    await deleteAlert(ruleId);
    setAlerts((prev) => prev.filter((r) => r.id !== ruleId));
    addToast("Alert rule deleted");
  }

  async function handleCreateAlertFromText(payload) {
    const created = await createAlertFromText(payload);
    setAlerts((prev) => [created, ...prev]);
    addToast("Plain-English alert created");
  }

  async function handleOpenCleaner() {
    if (!activeDataset) return;
    setCleanerOpen(true);
    setCleanerLoading(true);
    setCleanerError(null);
    setCleanerPlan(null);
    try {
      const plan = await previewCleanPlan(activeDataset.id);
      setCleanerPlan(plan);
    } catch (err) {
      setCleanerError(err.message);
    } finally {
      setCleanerLoading(false);
    }
  }

  async function handleApplyCleanPlan(approvedIds) {
    if (!activeDataset) return;
    setCleanerApplying(true);
    setCleanerError(null);
    try {
      const result = await applyCleanPlan(activeDataset.id, approvedIds, true);
      delete datasetCacheRef.current[activeDataset.id];
      const refreshedDs = await fetchDataset(activeDataset.id);
      setActiveDataset(refreshedDs);
      setDatasets((prev) =>
        prev.map((d) =>
          d.id === refreshedDs.id
            ? { ...d, row_count: refreshedDs.row_count, column_count: refreshedDs.columns.length }
            : d
        )
      );
      setCleanerOpen(false);
      addToast(result.message || "Dataset cleaned safely");
    } catch (err) {
      setCleanerError(err.message);
    } finally {
      setCleanerApplying(false);
    }
  }

  function handleChartDrillDown(label) {
    if (!activeDataset || sending) return;
    handleSend(`Break down details specifically for "${label}".`);
  }

  function stopVoiceHardware() {
    if (audioRafRef.current) cancelAnimationFrame(audioRafRef.current);
    audioRafRef.current = null;
    if (voiceTimerRef.current) clearInterval(voiceTimerRef.current);
    voiceTimerRef.current = null;
    if (audioStreamRef.current) {
      audioStreamRef.current.getTracks().forEach((t) => t.stop());
      audioStreamRef.current = null;
    }
    if (audioCtxRef.current && audioCtxRef.current.state !== "closed") {
      audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
  }

  async function handleVoiceToggle() {
    // If already recording, stop & send audio to Groq Whisper
    if (listening && mediaRecorderRef.current) {
      mediaRecorderRef.current.stop();
      setListening(false);
      return;
    }

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      addToast("Microphone recording is not supported in this browser", "error");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      audioStreamRef.current = stream;
      audioChunksRef.current = [];
      peakLevelRef.current = 0;

      // Live real-time waveform bars inside the composer box
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        const ctx = new AudioCtx();
        audioCtxRef.current = ctx;
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 64;
        const src = ctx.createMediaStreamSource(stream);
        src.connect(analyser);
        const data = new Uint8Array(analyser.frequencyBinCount);
        const draw = () => {
          analyser.getByteFrequencyData(data);
          const bars = Array.from({ length: 14 }, (_, i) => {
            const val = data[Math.min(i + 1, data.length - 1)] || 0;
            const norm = val / 170;
            if (norm > peakLevelRef.current) peakLevelRef.current = norm;
            return Math.max(0.16, Math.min(1, norm));
          });
          setVoiceLevels(bars);
          audioRafRef.current = requestAnimationFrame(draw);
        };
        draw();
      }

      const preferredMime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
          ? "audio/webm"
          : "";
      const recorder = preferredMime
        ? new MediaRecorder(stream, { mimeType: preferredMime, audioBitsPerSecond: 32000 })
        : new MediaRecorder(stream, { audioBitsPerSecond: 32000 });

      recorder.ondataavailable = (evt) => {
        if (evt.data && evt.data.size > 0) audioChunksRef.current.push(evt.data);
      };

      recorder.onstop = async () => {
        stopVoiceHardware();
        const blob = new Blob(audioChunksRef.current, { type: recorder.mimeType || "audio/webm" });
        audioChunksRef.current = [];
        mediaRecorderRef.current = null;
        if (blob.size < 500) {
          addToast("Recording too short — speak for a second and tap Stop", "error");
          return;
        }
        if (peakLevelRef.current < 0.03) {
          addToast("Mic recorded silence — check Windows Sound Input or unmute mic", "error");
          return;
        }
        setTranscribing(true);
        try {
          const ext = blob.type.includes("mp4") ? "mp4" : "webm";
          const res = await transcribeAudio(blob, `voice.${ext}`);
          if (res.text) {
            setInput((prev) => `${prev} ${res.text}`.trim());
            composerRef.current?.focus();
            addToast("Voice transcribed");
          }
        } catch (err) {
          addToast(err.message || "Transcription failed", "error");
        } finally {
          setTranscribing(false);
        }
      };

      mediaRecorderRef.current = recorder;
      setVoiceSeconds(0);
      voiceTimerRef.current = setInterval(() => setVoiceSeconds((s) => s + 1), 1000);
      recorder.start();
      setListening(true);
    } catch {
      stopVoiceHardware();
      setListening(false);
      addToast("Allow microphone permission in your browser bar", "error");
    }
  }

  const quickPrompts = activeDataset
    ? [
        "Summarize the key patterns in this dataset",
        "Find outliers in the main numeric column",
        "Show summary statistics for all numeric columns",
      ]
    : [];

  const statusDotClass =
    health?.status === "offline"
      ? "offline"
      : health?.status === "degraded" || health?.status === "waking"
        ? "warn"
        : "";

  const statusLabel =
    health?.status === "offline"
      ? "Service offline"
      : health?.status === "waking"
        ? "Waking up server..."
        : health?.status === "degraded"
          ? "Database needs attention"
          : health
            ? "Ready"
            : "Starting up...";

  return (
    <div
      className="app-shell"
      onDragOver={(e) => {
        if (e.dataTransfer?.types?.includes("Files")) {
          e.preventDefault();
          setGlobalDrag(true);
        }
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target || e.clientX === 0 || e.clientY === 0) {
          setGlobalDrag(false);
        }
      }}
      onDrop={(e) => {
        e.preventDefault();
        setGlobalDrag(false);
        const f = e.dataTransfer?.files?.[0];
        if (f) handleUploadFile(f, null);
      }}
    >
      {globalDrag && (
        <div className="drag-overlay">
          <div className="drag-overlay-card">
            <IconUpload size={32} />
            <h3>Drop your spreadsheet to import</h3>
            <p>Supports CSV, XLSX, and XLS files</p>
          </div>
        </div>
      )}

      <Sidebar
        datasets={datasets}
        activeDataset={activeDataset}
        onSelectDataset={handleSelectDataset}
        onDeleteDataset={handleDeleteDataset}
        onUploadFile={handleUploadFile}
        onInspectSheets={fetchExcelSheets}
        onInspectStructure={inspectUploadStructure}
        onAskColumn={handleAskColumn}
        onToggleIdentifier={handleToggleIdentifier}
        uploading={uploading}
        uploadError={uploadError}
      />

      <main className="main-panel">
        <header className="topbar">
          <div className="topbar-title-group">
            <h2>{activeDataset ? activeDataset.original_filename : "Ledger Workbench"}</h2>
            <div className="status-line">
              <span className={`status-dot ${statusDotClass}`} />
              <span>{statusLabel}</span>
            </div>
          </div>

          {activeDataset && (
            <div className="topbar-actions">
              <div className="segmented" role="tablist" aria-label="Workspace views">
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "chat"}
                  className={`seg-btn ${activeTab === "chat" ? "active" : ""}`}
                  onClick={() => setActiveTab("chat")}
                >
                  <IconChat size={13} />
                  Ask &amp; Explore
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "dashboard"}
                  className={`seg-btn ${activeTab === "dashboard" ? "active" : ""}`}
                  onClick={() => setActiveTab("dashboard")}
                >
                  <IconDashboard size={13} />
                  Dashboard
                  <span className="seg-count">{dashboardItems.length}</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "alerts"}
                  className={`seg-btn ${activeTab === "alerts" ? "active" : ""}`}
                  onClick={() => setActiveTab("alerts")}
                >
                  <IconBell size={13} />
                  Alerts
                  <span className="seg-count">{alerts.length}</span>
                </button>
              </div>
              <button
                type="button"
                className="btn-ghost small"
                disabled={briefLoading}
                onClick={handleGenerateBrief}
              >
                <IconSparkle size={13} />
                {briefLoading ? "Briefing..." : "Executive brief"}
              </button>
              {sessionId && (
                <a
                  className="btn-ghost small"
                  href={getReportUrl(sessionId)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <IconDownload size={13} />
                  Report
                </a>
              )}
              {messages.length > 0 && activeTab === "chat" && (
                <button type="button" className="btn-ghost small" onClick={handleNewChat}>
                  New thread
                </button>
              )}
              <button
                type="button"
                className="btn-ghost small"
                onClick={() => setDarkMode((v) => !v)}
                title={darkMode ? "Switch to light mode" : "Switch to dark mode"}
                aria-label="Toggle color theme"
              >
                {darkMode ? <IconSun size={14} /> : <IconMoon size={14} />}
              </button>
            </div>
          )}
        </header>

        <section className="workspace-scroll">
          <div className="content-column">
            {uploading ? (
              <UploadProgress filename={uploadMeta?.name} fileSizeMb={uploadMeta?.sizeMb} />
            ) : !activeDataset ? (
              <div className="hero-sheet">
                <div>
                  <h2>Ask plain-English questions about any spreadsheet</h2>
                  <p>
                    Drop any Excel or CSV file onto this window. Ledger automatically organizes
                    your data, checks it for errors, and gives you clear answers, charts,
                    dashboards, and shareable reports — no formulas or coding required.
                  </p>
                  <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                    <span className="route-pill">Accurate numbers</span>
                    <span className="route-pill analytics">Smart insights</span>
                    <span className="route-pill direct">Shareable reports</span>
                  </div>
                </div>
                <div className="hero-preview" aria-hidden="true">
                  <div className="hero-mini-bars">
                    <div className="mini-bar" style={{ height: "42%" }} />
                    <div className="mini-bar alt" style={{ height: "64%" }} />
                    <div className="mini-bar" style={{ height: "54%" }} />
                    <div className="mini-bar alt" style={{ height: "86%" }} />
                    <div className="mini-bar" style={{ height: "72%" }} />
                    <div className="mini-bar alt" style={{ height: "98%" }} />
                  </div>
                  <div className="hero-mini-sql">
                    SELECT city, SUM(revenue) AS total<br />
                    FROM dataset_sales<br />
                    GROUP BY city ORDER BY total DESC;
                  </div>
                </div>
              </div>
            ) : (
              <>
                <DatasetOverviewStrip dataset={activeDataset} onOpenCleaner={handleOpenCleaner} />

                {activeTab === "dashboard" ? (
                  <DashboardView
                    items={dashboardItems}
                    onRefresh={handleRefreshDashboard}
                    onDelete={handleDeleteDashboard}
                  />
                ) : activeTab === "alerts" ? (
                  <AlertsView
                    dataset={activeDataset}
                    alerts={alerts}
                    onCreate={handleCreateAlert}
                    onCreateFromText={handleCreateAlertFromText}
                    onRunOne={handleRunAlert}
                    onRunAll={handleRunAllAlerts}
                    onDelete={handleDeleteAlert}
                  />
                ) : (
                  <>
                    {brief && (
                      <div className="brief-card">
                        <div className="brief-header">
                          <h4>
                            <IconSparkle size={15} />
                            {brief.headline}
                          </h4>
                          <button
                            type="button"
                            className="icon-btn"
                            aria-label="Dismiss brief"
                            onClick={() => setBrief(null)}
                          >
                            <IconX size={15} />
                          </button>
                        </div>
                        <div className="brief-metrics">
                          {brief.key_metrics.map((m, i) => (
                            <div key={i} className="metric-tile">
                              <span className="metric-label">{m.label}</span>
                              <span className="metric-val">{m.value}</span>
                            </div>
                          ))}
                        </div>
                        <ul className="brief-list">
                          {brief.bullet_points.map((b, i) => (
                            <li key={i}>{b}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {messages.length === 0 ? (
                      <div className="welcome-panel">
                        <h3>Start exploring {activeDataset.original_filename}</h3>
                        <p>
                          Click a prompt below, expand any column in the left rail to analyze it,
                          or press <strong>Ctrl+K</strong> to type your own question.
                        </p>
                        <div className="starter-grid">
                          {activeDataset.suggested_questions?.map((q, idx) => (
                            <button
                              key={idx}
                              type="button"
                              className="starter-row"
                              onClick={() => handleSend(q)}
                            >
                              <span className="starter-row-icon">
                                <IconSparkle size={14} />
                              </span>
                              <span>{q}</span>
                            </button>
                          ))}
                        </div>
                        {activeDataset.preview_rows?.length > 0 && (
                          <div className="initial-preview">
                            <DataTable
                              compact
                              preview={{
                                columns: activeDataset.columns.map((c) => c.name),
                                rows: activeDataset.preview_rows,
                                returned_rows: activeDataset.row_count,
                                truncated: activeDataset.row_count > activeDataset.preview_rows.length,
                              }}
                            />
                          </div>
                        )}
                      </div>
                    ) : (
                      messages.map((msg) => (
                        <div key={msg.id} className={`message ${msg.role}`}>
                          {msg.role === "user" ? (
                            <div className="user-bubble">{msg.content}</div>
                          ) : (
                            <NotebookCell
                              msg={msg}
                              isPinned={Boolean(pinnedIds[msg.id])}
                              onPin={handlePinMessage}
                              onDrillDown={handleChartDrillDown}
                              onToast={addToast}
                            />
                          )}
                        </div>
                      ))
                    )}

                    {sending && (
                      <PipelineStepper currentNode={activeNode} statusText={statusText} />
                    )}
                  </>
                )}
              </>
            )}

            {chatError && <div className="error-box">{chatError}</div>}
            <div ref={endRef} />
          </div>
        </section>

        {activeTab === "chat" && (
          <div className="composer-dock">
            <div className="composer-inner">
              {activeDataset && messages.length > 0 && (
                <div className="quick-prompts">
                  {quickPrompts.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className="quick-chip"
                      disabled={sending}
                      onClick={() => handleSend(prompt)}
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              )}
              <form
                className={`composer-form ${listening ? "recording" : ""}`}
                onSubmit={(e) => {
                  e.preventDefault();
                  handleSend();
                }}
              >
                {listening ? (
                  <div className="inline-voice-bar" aria-live="polite">
                    <div className="inline-wave-orb" />
                    <div className="inline-wave-bars" aria-hidden="true">
                      {voiceLevels.map((lvl, idx) => (
                        <span
                          key={idx}
                          className="inline-wave-pill"
                          style={{ height: `${Math.round(6 + lvl * 22)}px` }}
                        />
                      ))}
                    </div>
                    <span className="inline-voice-label">
                      Listening • 0:{String(voiceSeconds).padStart(2, "0")}
                    </span>
                  </div>
                ) : (
                  <input
                    ref={composerRef}
                    type="text"
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    placeholder={
                      transcribing
                        ? "Transcribing your voice..."
                        : activeDataset
                          ? `Ask about ${activeDataset.original_filename}...`
                          : "Import a CSV or Excel file to begin"
                    }
                    disabled={!activeDataset || sending || transcribing}
                  />
                )}
                <span className="kbd-hint">Ctrl+K</span>
                <button
                  type="button"
                  className={`btn-ghost small mic-btn ${listening ? "listening" : ""}`}
                  onClick={handleVoiceToggle}
                  disabled={!activeDataset || sending || transcribing}
                  title={listening ? "Stop recording and transcribe" : "Ask with voice"}
                  aria-label={listening ? "Stop recording" : "Ask with voice"}
                >
                  {listening ? <IconCheck size={15} /> : transcribing ? <span className="spinner" /> : <IconMic size={15} />}
                </button>
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={!activeDataset || !input.trim() || sending || listening || transcribing}
                >
                  <IconSend size={14} />
                  {sending ? "Thinking..." : "Ask"}
                </button>
              </form>
            </div>
          </div>
        )}
      </main>

      {cleanerOpen && (
        <DataCleanerModal
          key={cleanerPlan ? "ready" : "loading"}
          plan={cleanerPlan}
          loading={cleanerLoading}
          applying={cleanerApplying}
          error={cleanerError}
          onClose={() => setCleanerOpen(false)}
          onApply={handleApplyCleanPlan}
        />
      )}

      {toasts.length > 0 && (
        <div className="toast-stack" role="status" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className={`toast ${t.kind}`}>
              <span className="toast-dot" />
              <span>{t.text}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
