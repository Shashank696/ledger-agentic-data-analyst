import { useMemo, useState } from "react";

function escapeCsvCell(value) {
  if (value === null || value === undefined) return "";
  const str = String(value);
  if (str.includes(",") || str.includes('"') || str.includes("\n")) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

function downloadCsv(columns, rows, filename = "query_result.csv") {
  const header = columns.map(escapeCsvCell).join(",");
  const body = rows.map((r) => columns.map((c) => escapeCsvCell(r[c])).join(",")).join("\n");
  const blob = new Blob([`${header}\n${body}`], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.setAttribute("download", filename);
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export default function DataTable({ preview, compact = false }) {
  const [query, setQuery] = useState("");
  const [sortCol, setSortCol] = useState(null);
  const [sortDir, setSortDir] = useState("asc");

  const columns = useMemo(() => preview?.columns || [], [preview?.columns]);
  const rawRows = useMemo(() => preview?.rows || [], [preview?.rows]);

  const filteredAndSorted = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = q
      ? rawRows.filter((row) =>
          columns.some((c) => String(row[c] ?? "").toLowerCase().includes(q))
        )
      : [...rawRows];

    if (sortCol) {
      list.sort((a, b) => {
        const av = a[sortCol];
        const bv = b[sortCol];
        if (av == null && bv == null) return 0;
        if (av == null) return 1;
        if (bv == null) return -1;
        const an = Number(av);
        const bn = Number(bv);
        const cmp =
          !Number.isNaN(an) && !Number.isNaN(bn) && av !== "" && bv !== ""
            ? an - bn
            : String(av).localeCompare(String(bv));
        return sortDir === "asc" ? cmp : -cmp;
      });
    }
    return list;
  }, [rawRows, columns, query, sortCol, sortDir]);

  if (!preview || !columns.length || !rawRows.length) return null;

  function handleSort(col) {
    if (sortCol === col) {
      setSortDir((prev) => (prev === "asc" ? "desc" : "asc"));
    } else {
      setSortCol(col);
      setSortDir("asc");
    }
  }

  return (
    <div className={`table-card ${compact ? "compact" : ""}`}>
      <div className="table-toolbar">
        <span className="table-meta">
          Showing {filteredAndSorted.length} of {preview.returned_rows ?? rawRows.length} rows
          {preview.truncated ? " (truncated at row limit)" : ""}
        </span>
        <div className="table-controls">
          {rawRows.length >= 4 && (
            <input
              type="search"
              className="table-search"
              placeholder="Filter rows..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Filter table rows"
            />
          )}
          <button
            type="button"
            className="btn-ghost small"
            onClick={() => downloadCsv(columns, filteredAndSorted)}
          >
            Export CSV
          </button>
        </div>
      </div>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {columns.map((col) => (
                <th key={col}>
                  <button
                    type="button"
                    className="sort-th"
                    onClick={() => handleSort(col)}
                    title={`Sort by ${col}`}
                  >
                    <span>{col}</span>
                    {sortCol === col && (
                      <span className="sort-indicator">{sortDir === "asc" ? "▲" : "▼"}</span>
                    )}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredAndSorted.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="null-pill">
                  No rows match “{query}”.
                </td>
              </tr>
            ) : (
              filteredAndSorted.map((row, idx) => (
                <tr key={idx}>
                  {columns.map((col) => (
                    <td key={col}>
                      {row[col] === null || row[col] === undefined ? (
                        <span className="null-pill">empty</span>
                      ) : (
                        String(row[col])
                      )}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
