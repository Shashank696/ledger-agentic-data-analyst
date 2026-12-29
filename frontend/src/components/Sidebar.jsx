import { useRef, useState } from "react";
import { IconChevron, IconTrash, IconUpload } from "./Icons";

function friendlyType(inferredType) {
  const map = {
    integer: "number",
    float: "number",
    currency: "money",
    boolean: "yes / no",
    date: "date",
    datetime: "date & time",
    text: "text",
  };
  return map[inferredType] || inferredType;
}

function typeTagClass(inferredType) {
  if (inferredType === "currency") return "money";
  if (inferredType === "integer" || inferredType === "float") return "num";
  if (inferredType === "date" || inferredType === "datetime") return "date";
  if (inferredType === "boolean") return "bool";
  return "";
}

export default function Sidebar({
  datasets,
  activeDataset,
  onSelectDataset,
  onDeleteDataset,
  onUploadFile,
  onInspectSheets,
  onInspectStructure,
  onAskColumn,
  onToggleIdentifier,
  uploading,
  uploadError,
}) {
  const inputRef = useRef(null);
  const [pendingFile, setPendingFile] = useState(null);
  const [sheets, setSheets] = useState([]);
  const [selectedSheet, setSelectedSheet] = useState("");
  const [blocks, setBlocks] = useState([]);
  const [selectedBlock, setSelectedBlock] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const [expandedCol, setExpandedCol] = useState(null);

  async function handleFilePicked(file) {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (lower.endsWith(".xlsx") || lower.endsWith(".xls")) {
      try {
        if (onInspectStructure) {
          const info = await onInspectStructure(file);
          if (info.is_unstructured && info.blocks?.length > 0) {
            setPendingFile(file);
            setSheets(info.available_sheets || []);
            setSelectedSheet(info.sheet_name || "");
            setBlocks(info.blocks);
            setSelectedBlock(info.blocks[0].id);
            return;
          }
          if (info.available_sheets && info.available_sheets.length > 1) {
            setPendingFile(file);
            setSheets(info.available_sheets);
            setSelectedSheet(info.available_sheets[0]);
            setBlocks([]);
            setSelectedBlock("");
            return;
          }
        } else {
          const res = await onInspectSheets(file);
          if (res.sheets && res.sheets.length > 1) {
            setPendingFile(file);
            setSheets(res.sheets);
            setSelectedSheet(res.sheets[0]);
            return;
          }
        }
      } catch {
        // Proceed with default sheet
      }
    }
    setPendingFile(null);
    setSheets([]);
    setBlocks([]);
    setSelectedBlock("");
    onUploadFile(file, null, null);
  }

  function handleConfirmSheet() {
    if (!pendingFile) return;
    onUploadFile(pendingFile, selectedSheet || null, selectedBlock || null);
    setPendingFile(null);
    setSheets([]);
    setBlocks([]);
    setSelectedBlock("");
  }

  function buildColumnPrompt(col) {
    if (["integer", "float", "currency"].includes(col.inferred_type)) {
      return `Give me summary statistics and outliers for ${col.name}.`;
    }
    if (col.inferred_type === "date" || col.inferred_type === "datetime") {
      return `Show record counts over time grouped by ${col.name}.`;
    }
    return `Show the distribution of values in ${col.name}.`;
  }

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">L</div>
        <div>
          <h1>Ledger</h1>
          <p className="brand-sub">Smart Data Assistant</p>
        </div>
      </div>

      <div
        role="button"
        tabIndex={0}
        className={`dropzone ${dragActive ? "active" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragActive(true);
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragActive(false);
          const f = e.dataTransfer.files?.[0];
          if (f) handleFilePicked(f);
        }}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".csv,.xlsx,.xls"
          style={{ display: "none" }}
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) handleFilePicked(f);
            e.target.value = "";
          }}
        />
        <div className="dropzone-icon">
          <IconUpload size={16} />
        </div>
        <div>
          <span className="dropzone-title">
            {uploading ? "Cleaning dataset..." : "Import spreadsheet"}
          </span>
          <span className="dropzone-sub">CSV, XLSX, or XLS</span>
        </div>
      </div>

      {pendingFile && (sheets.length > 1 || blocks.length > 0) && (
        <div className="sheet-picker">
          <div>
            {blocks.length > 0
              ? `Multi-section sheet detected in ${pendingFile.name}:`
              : `Choose a sheet from ${pendingFile.name}`}
          </div>
          {sheets.length > 1 && (
            <select value={selectedSheet} onChange={(e) => setSelectedSheet(e.target.value)}>
              {sheets.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          )}
          {blocks.length > 0 && (
            <select value={selectedBlock} onChange={(e) => setSelectedBlock(e.target.value)}>
              {blocks.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.title} ({b.kind.replace("_", " ")}, {b.rows}×{b.columns})
                </option>
              ))}
              <option value="">Import full raw sheet anyway</option>
            </select>
          )}
          <div className="sheet-actions">
            <button type="button" className="btn-primary small" onClick={handleConfirmSheet}>
              {blocks.length > 0 ? "Import block" : "Import sheet"}
            </button>
            <button
              type="button"
              className="btn-ghost small"
              onClick={() => {
                setPendingFile(null);
                setSheets([]);
                setBlocks([]);
                setSelectedBlock("");
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {uploadError && <div className="error-box">{uploadError}</div>}

      <div className="sidebar-section">
        <div className="section-heading">
          <span>Datasets</span>
          <span className="section-count">{datasets.length}</span>
        </div>
        <div className="dataset-list">
          {datasets.length === 0 ? (
            <div className="empty-hint-rail">No datasets yet. Drop a file anywhere.</div>
          ) : (
            datasets.map((ds) => (
              <div
                key={ds.id}
                className={`dataset-item ${activeDataset?.id === ds.id ? "selected" : ""}`}
                onClick={() => onSelectDataset(ds.id)}
              >
                <div className="dataset-item-main">
                  <div className="dataset-name">{ds.original_filename}</div>
                  <div className="dataset-sub">
                    {ds.row_count.toLocaleString()} rows, {ds.column_count} cols
                  </div>
                </div>
                <button
                  type="button"
                  className="rail-icon-btn"
                  title="Delete dataset"
                  aria-label={`Delete ${ds.original_filename}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onDeleteDataset(ds.id);
                  }}
                >
                  <IconTrash size={14} />
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      {activeDataset && (
        <div className="sidebar-section schema-section">
          <div className="section-heading">
            <span>Your columns</span>
            <span className="section-count">{activeDataset.columns.length}</span>
          </div>
          {activeDataset.quality_report?.warnings?.map((w, i) => (
            <div key={i} className="quality-warning">
              {w}
            </div>
          ))}
          <div className="column-list">
            {activeDataset.columns.map((col) => {
              const isOpen = expandedCol === col.name;
              return (
                <div
                  key={col.name}
                  className={`column-item ${isOpen ? "expanded" : ""}`}
                >
                  <button
                    type="button"
                    className="column-trigger"
                    onClick={() => setExpandedCol(isOpen ? null : col.name)}
                    aria-expanded={isOpen}
                  >
                    <span className="col-left">
                      <IconChevron size={13} open={isOpen} />
                      <span className="column-name">{col.name}</span>
                    </span>
                    <span className="col-tags">
                      {col.is_identifier && <span className="id-pill">ID</span>}
                      <span className={`type-tag ${typeTagClass(col.inferred_type)}`}>
                        {friendlyType(col.inferred_type)}
                        {col.currency_symbol ? ` ${col.currency_symbol}` : ""}
                      </span>
                    </span>
                  </button>
                  {isOpen && (
                    <div className="column-details">
                      {col.original_name !== col.name && (
                        <div>
                          <strong>Original:</strong> {col.original_name}
                        </div>
                      )}
                      <div>
                        <strong>Unique:</strong> {col.unique_count.toLocaleString()}{" "}
                        {col.null_pct > 0 ? `(${col.null_pct}% empty)` : "(complete)"}
                      </div>
                      {col.min_value !== null && col.max_value !== null && (
                        <div>
                          <strong>Range:</strong> {col.min_value} to {col.max_value}
                        </div>
                      )}
                      {col.top_values?.length > 0 && (
                        <div>
                          <strong>Values:</strong> {col.top_values.slice(0, 4).join(", ")}
                        </div>
                      )}
                      <div className="col-detail-actions">
                        {onAskColumn && (
                          <button
                            type="button"
                            className="col-action-btn"
                            onClick={() => onAskColumn(buildColumnPrompt(col))}
                          >
                            Analyze column
                          </button>
                        )}
                        {onToggleIdentifier && (
                          <button
                            type="button"
                            className="col-action-btn secondary"
                            onClick={() => onToggleIdentifier(col.name, !col.is_identifier)}
                          >
                            {col.is_identifier ? "Treat as metric" : "Mark as ID"}
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </aside>
  );
}
