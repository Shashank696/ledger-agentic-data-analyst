import { useState } from "react";
import { IconShield, IconX } from "./Icons";

export default function DataCleanerModal({
  plan,
  loading,
  applying,
  error,
  onClose,
  onApply,
}) {
  const [selectedIds, setSelectedIds] = useState(() =>
    (plan?.actions || []).filter((a) => a.selected_by_default).map((a) => a.id)
  );
  const [confirmed, setConfirmed] = useState(false);

  function toggleAction(id) {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Review data cleaning plan">
      <div className="modal-card">
        <div className="modal-head">
          <div className="modal-title">
            <IconShield size={18} />
            <h3>Review cleaning plan</h3>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close">
            <IconX size={16} />
          </button>
        </div>

        {loading ? (
          <div className="modal-body">
            <div className="pipeline-steps">
              <span className="spinner" />
              <span>Scanning dataset safely in read-only mode...</span>
            </div>
          </div>
        ) : (
          <div className="modal-body">
            <div className="cleaner-notice">
              <strong>No data has been modified yet.</strong> Private data is only changed after
              you review the exact actions below and confirm.
            </div>

            {plan && (
              <div className="cleaner-meta">
                <span>Current rows: <strong>{plan.original_rows.toLocaleString()}</strong></span>
                <span>Estimated after: <strong>{plan.estimated_rows_after.toLocaleString()}</strong></span>
              </div>
            )}

            {plan?.actions?.length === 0 ? (
              <div className="empty-hint">
                This dataset looks clean — no duplicates, whitespace issues, or empty cells found.
              </div>
            ) : (
              <div className="cleaner-actions">
                {plan?.actions?.map((action) => {
                  const checked = selectedIds.includes(action.id);
                  return (
                    <label key={action.id} className={`clean-action-row ${checked ? "checked" : ""}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleAction(action.id)}
                      />
                      <div className="clean-action-info">
                        <strong>{action.description}</strong>
                        <span>
                          {action.affected_count.toLocaleString()} affected •{" "}
                          <em className={`risk-tag ${action.risk_level}`}>{action.risk_level} risk</em>
                        </span>
                      </div>
                    </label>
                  );
                })}
              </div>
            )}

            {plan?.actions?.length > 0 && (
              <label className="confirm-gate">
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />
                <span>
                  I reviewed the selected actions and approve modifying this dataset.
                </span>
              </label>
            )}

            {error && <div className="error-box">{error}</div>}
          </div>
        )}

        <div className="modal-foot">
          <button type="button" className="btn-ghost" onClick={onClose}>
            Cancel
          </button>
          {plan?.actions?.length > 0 && (
            <button
              type="button"
              className="btn-primary"
              disabled={!confirmed || selectedIds.length === 0 || applying}
              onClick={() => onApply(selectedIds)}
            >
              {applying ? "Applying approved changes..." : `Approve and apply (${selectedIds.length})`}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
