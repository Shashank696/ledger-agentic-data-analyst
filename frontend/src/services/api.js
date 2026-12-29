const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

async function parseError(res) {
  try {
    const data = await res.json();
    return data.detail || data.message || `Request failed (${res.status})`;
  } catch {
    return `Request failed (${res.status})`;
  }
}

export async function checkHealth() {
  const res = await fetch(`${API_BASE}/health`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function fetchDatasets() {
  const res = await fetch(`${API_BASE}/datasets`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function fetchDataset(datasetId) {
  const res = await fetch(`${API_BASE}/datasets/${datasetId}`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function deleteDataset(datasetId) {
  const res = await fetch(`${API_BASE}/datasets/${datasetId}`, { method: "DELETE" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function fetchExcelSheets(file) {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_BASE}/upload/sheets`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function inspectUploadStructure(file, sheetName = null) {
  const form = new FormData();
  form.append("file", file);
  if (sheetName) form.append("sheet_name", sheetName);
  const res = await fetch(`${API_BASE}/upload/inspect`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function uploadDataset(file, sheetName = null, blockId = null) {
  const form = new FormData();
  form.append("file", file);
  if (sheetName) form.append("sheet_name", sheetName);
  if (blockId) form.append("block_id", blockId);
  const res = await fetch(`${API_BASE}/upload`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function fetchSessionHistory(sessionId) {
  const res = await fetch(`${API_BASE}/sessions/${sessionId}`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function streamChat({ datasetId, sessionId, message, onStatus }) {
  const res = await fetch(`${API_BASE}/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dataset_id: datasetId,
      session_id: sessionId || null,
      message,
    }),
  });

  if (!res.ok || !res.body) {
    throw new Error(await parseError(res));
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalPayload = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() || "";

    for (const chunk of chunks) {
      const line = chunk.trim();
      if (!line.startsWith("data:")) continue;
      const jsonStr = line.slice(5).trim();
      if (!jsonStr) continue;
      const evt = JSON.parse(jsonStr);
      if (evt.type === "status" && onStatus) {
        onStatus(evt);
      } else if (evt.type === "result") {
        finalPayload = evt.payload;
      } else if (evt.type === "error") {
        throw new Error(evt.message || "Streaming error occurred.");
      }
    }
  }

  if (!finalPayload) {
    throw new Error("Stream ended without a final response.");
  }
  return finalPayload;
}

// --- Business Features: Dashboard, Alerts, Executive Brief & Report ---
export function getReportUrl(sessionId) {
  return `${API_BASE}/sessions/${sessionId}/report`;
}

export async function fetchDashboard(datasetId) {
  const res = await fetch(`${API_BASE}/dashboard/${datasetId}`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function pinDashboardItem(payload) {
  const res = await fetch(`${API_BASE}/dashboard`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function refreshDashboardItem(itemId) {
  const res = await fetch(`${API_BASE}/dashboard/${itemId}/refresh`, { method: "POST" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function deleteDashboardItem(itemId) {
  const res = await fetch(`${API_BASE}/dashboard/${itemId}`, { method: "DELETE" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function fetchAlerts(datasetId) {
  const res = await fetch(`${API_BASE}/alerts/${datasetId}`);
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function createAlert(payload) {
  const res = await fetch(`${API_BASE}/alerts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function runAlert(ruleId) {
  const res = await fetch(`${API_BASE}/alerts/${ruleId}/run`, { method: "POST" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function runAllAlerts(datasetId) {
  const res = await fetch(`${API_BASE}/alerts/${datasetId}/run-all`, { method: "POST" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function deleteAlert(ruleId) {
  const res = await fetch(`${API_BASE}/alerts/${ruleId}`, { method: "DELETE" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function generateExecutiveBrief(datasetId) {
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/brief`, { method: "POST" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function createAlertFromText({ datasetId, instruction, webhookUrl = null }) {
  const res = await fetch(`${API_BASE}/alerts/from-text`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dataset_id: datasetId,
      instruction,
      webhook_url: webhookUrl || null,
    }),
  });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function previewCleanPlan(datasetId) {
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/clean/plan`, { method: "POST" });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function applyCleanPlan(datasetId, approvedActionIds, confirmed) {
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/clean/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      approved_action_ids: approvedActionIds,
      confirmed,
    }),
  });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function transcribeAudio(audioBlob, filename = "voice.webm") {
  const form = new FormData();
  form.append("file", audioBlob, filename);
  const res = await fetch(`${API_BASE}/transcribe`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}

export async function toggleColumnIdentifier(datasetId, columnName, isIdentifier) {
  const res = await fetch(
    `${API_BASE}/datasets/${datasetId}/columns/${encodeURIComponent(columnName)}?is_identifier=${isIdentifier}`,
    { method: "PATCH" }
  );
  if (!res.ok) throw new Error(await parseError(res));
  return res.json();
}
