import { useState } from "react";
import DataTable from "./DataTable";
import PlotlyChart from "./PlotlyChart";

export default function DashboardView({ items, onRefresh, onDelete }) {
  const [refreshingId, setRefreshingId] = useState(null);

  async function handleRefresh(id) {
    setRefreshingId(id);
    try {
      await onRefresh(id);
    } finally {
      setRefreshingId(null);
    }
  }

  if (!items.length) {
    return (
      <div className="welcome-panel">
        <h3>No pinned cards yet</h3>
        <p>
          Go to <strong>Ask &amp; Explore</strong> and click <strong>Pin</strong> on any answer
          to save your favorite charts and tables here.
        </p>
      </div>
    );
  }

  return (
    <div className="dashboard-grid">
      {items.map((item) => (
        <div key={item.id} className="dash-card">
          <div className="dash-card-header">
            <div>
              <span className="route-pill">{item.route}</span>
              <h4>{item.title}</h4>
            </div>
            <div className="dash-actions">
              {item.route === "sql" && (
                <button
                  type="button"
                  className="btn-ghost small"
                  disabled={refreshingId === item.id}
                  onClick={() => handleRefresh(item.id)}
                >
                  {refreshingId === item.id ? "Refreshing..." : "Refresh"}
                </button>
              )}
              <button
                type="button"
                className="icon-btn"
                title="Remove card"
                aria-label={`Remove ${item.title}`}
                onClick={() => onDelete(item.id)}
              >
                ×
              </button>
            </div>
          </div>
          <p className="dash-summary">{item.summary}</p>
          {item.plotly_json && <PlotlyChart spec={item.plotly_json} />}
          {item.table_preview && <DataTable preview={item.table_preview} compact />}
          {item.refreshed_at && (
            <div className="dash-footer">
              Updated {new Date(item.refreshed_at).toLocaleString()}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
