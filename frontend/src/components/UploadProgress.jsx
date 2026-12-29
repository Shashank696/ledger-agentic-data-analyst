import { useEffect, useState } from "react";

const STAGES = [
  { label: "Reading your file", untilSec: 1.5 },
  { label: "Organizing columns & rows", untilSec: 4.5 },
  { label: "Recognizing dates, money & IDs", untilSec: 9 },
  { label: "Saving your file securely", untilSec: Infinity },
];

export default function UploadProgress({ filename, fileSizeMb }) {
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    const start = performance.now();
    const timer = setInterval(() => {
      setElapsed((performance.now() - start) / 1000);
    }, 100);
    return () => clearInterval(timer);
  }, []);

  const activeIdx = STAGES.findIndex((s) => elapsed < s.untilSec);
  const currentStage = activeIdx === -1 ? STAGES.length - 1 : activeIdx;
  const pct = Math.min(94, Math.round(95 * (1 - Math.exp(-elapsed / 10))));

  return (
    <div className="upload-roller-card" role="status" aria-live="polite">
      <div className="roller-visual" aria-hidden="true">
        <svg className="roller-svg" viewBox="0 0 100 100">
          <circle className="roller-track" cx="50" cy="50" r="42" />
          <circle className="roller-ring-outer" cx="50" cy="50" r="42" />
          <circle className="roller-ring-inner" cx="50" cy="50" r="30" />
          <circle className="roller-core" cx="50" cy="50" r="7" />
        </svg>
        <span className="roller-pct">{pct}%</span>
      </div>

      <div className="roller-content">
        <h3>Importing {filename || "dataset"}</h3>
        <p className="roller-sub">
          {STAGES[currentStage].label}
          {fileSizeMb ? ` • ${fileSizeMb} MB` : ""} •{" "}
          <span className="roller-timer">{elapsed.toFixed(1)}s elapsed</span>
        </p>

        <div className="roller-bar-track">
          <div className="roller-bar-fill" style={{ width: `${Math.max(8, pct)}%` }} />
        </div>

        <div className="roller-stages">
          {STAGES.map((stage, idx) => {
            const state = idx < currentStage ? "done" : idx === currentStage ? "active" : "";
            return (
              <span key={stage.label} className={`roller-stage-pill ${state}`}>
                <i className="stage-dot" />
                {stage.label}
              </span>
            );
          })}
        </div>

        <p className="roller-hint">
          Large files take a few extra seconds to save securely — keep this tab open and it will open automatically.
        </p>
      </div>
    </div>
  );
}
