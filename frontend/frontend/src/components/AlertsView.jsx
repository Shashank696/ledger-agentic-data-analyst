import { useState } from "react";

export default function AlertsView({
  dataset,
  alerts,
  onCreate,
  onCreateFromText,
  onRunOne,
  onRunAll,
  onDelete,
}) {
  const isIdLike = (name = "") => /(^|_)(id|uuid|zip|pin|phone|mobile|code|sku)($|_)/i.test(name);
  const numericCol = dataset?.columns?.find(
    (c) => ["integer", "float", "currency"].includes(c.inferred_type) && !c.is_identifier && !isIdLike(c.name)
  );
  const defaultSql = dataset
    ? numericCol
      ? `SELECT SUM("${numericCol.name}") FROM "${dataset.table_name}"`
      : `SELECT COUNT(*) FROM "${dataset.table_name}"`
    : "";

  const [nlInstruction, setNlInstruction] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [nlBusy, setNlBusy] = useState(false);

  const [name, setName] = useState("");
  const [sqlQuery, setSqlQuery] = useState(defaultSql);
  const [operator, setOperator] = useState("<");
  const [threshold, setThreshold] = useState("1000");
  const [submitting, setSubmitting] = useState(false);
  const [runningAll, setRunningAll] = useState(false);
  const [error, setError] = useState(null);

  async function handleNaturalSubmit(e) {
    e.preventDefault();
    if (!nlInstruction.trim() || !onCreateFromText) return;
    setNlBusy(true);
    setError(null);
    try {
      await onCreateFromText({
        datasetId: dataset.id,
        instruction: nlInstruction.trim(),
        webhookUrl: webhookUrl.trim() || null,
      });
      setNlInstruction("");
    } catch (err) {
      setError(err.message);
    } finally {
      setNlBusy(false);
    }
  }

  async function handleSubmit(e) {
    e.preventDefault();
    if (!name.trim() || !sqlQuery.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      await onCreate({
        dataset_id: dataset.id,
        name: name.trim(),
        sql_query: sqlQuery.trim(),
        operator,
        threshold: Number(threshold),
      });
      setName("");
    } catch (err) {
      setError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRunAll() {
    setRunningAll(true);
    try {
      await onRunAll();
    } finally {
      setRunningAll(false);
    }
  }

  return (
    <div className="alerts-panel">
      <div className="alerts-header">
        <div>
          <h3>Smart alerts</h3>
          <p>Set alerts in plain English and get notified when a key number crosses your target.</p>
        </div>
        {alerts.length > 0 && (
          <button
            type="button"
            className="btn-primary small"
            disabled={runningAll}
            onClick={handleRunAll}
          >
            {runningAll ? "Checking..." : "Run all checks"}
          </button>
        )}
      </div>

      <form className="alert-form" onSubmit={handleNaturalSubmit}>
        <strong style={{ fontSize: 13.5 }}>Quick plain-English alert</strong>
        <input
          type="text"
          placeholder="Example: Alert me if total sales drops below 50000"
          value={nlInstruction}
          onChange={(e) => setNlInstruction(e.target.value)}
          required
        />
        <input
          type="url"
          placeholder="Optional Slack / Discord / webhook URL when triggered"
          value={webhookUrl}
          onChange={(e) => setWebhookUrl(e.target.value)}
        />
        <div>
          <button type="submit" className="btn-primary small" disabled={nlBusy}>
            {nlBusy ? "Building & testing..." : "Create from plain English"}
          </button>
        </div>
      </form>

      <details className="sql-alert-details">
        <summary>Advanced: custom rule setup</summary>
        <form className="alert-form" style={{ marginTop: 10 }} onSubmit={handleSubmit}>
          <div className="alert-row">
            <input
              type="text"
              placeholder="Rule name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
            <select value={operator} onChange={(e) => setOperator(e.target.value)}>
              <option value="<">Less than</option>
              <option value="<=">At most</option>
              <option value=">">Greater than</option>
              <option value=">=">At least</option>
              <option value="==">Equals</option>
            </select>
            <input
              type="number"
              step="any"
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
              required
            />
          </div>
          <textarea
            rows={2}
            value={sqlQuery}
            onChange={(e) => setSqlQuery(e.target.value)}
            placeholder={`SELECT COUNT(*) FROM "${dataset?.table_name || "dataset"}"`}
            required
          />
          <div>
            <button type="submit" className="btn-ghost small" disabled={submitting}>
              {submitting ? "Testing rule..." : "Save custom SQL rule"}
            </button>
          </div>
        </form>
      </details>

      {error && <div className="error-box">{error}</div>}

      <div className="alerts-list">
        {alerts.length === 0 ? (
          <div className="empty-hint">No alert rules saved for this dataset yet.</div>
        ) : (
          alerts.map((rule) => (
            <div key={rule.id} className={`alert-card status-${rule.last_status}`}>
              <div className="alert-card-top">
                <div>
                  <span className={`alert-badge ${rule.last_status}`}>{rule.last_status}</span>
                  <strong>{rule.name}</strong>
                </div>
                <div className="dash-actions">
                  <button
                    type="button"
                    className="btn-ghost small"
                    onClick={() => onRunOne(rule.id)}
                  >
                    Run now
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    title="Delete rule"
                    aria-label={`Delete ${rule.name}`}
                    onClick={() => onDelete(rule.id)}
                  >
                    ×
                  </button>
                </div>
              </div>
              <div className="alert-msg">{rule.last_message || "Not checked yet."}</div>
              <pre className="alert-sql">{rule.sql_query}</pre>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
