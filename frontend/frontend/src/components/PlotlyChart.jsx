import { useEffect, useRef, useState } from "react";

let plotlyPromise = null;

const LEDGER_PALETTE = [
  "#0f766e",
  "#2563eb",
  "#d97706",
  "#6d28d9",
  "#be123c",
  "#475569",
];

function loadPlotly() {
  if (window.Plotly) return Promise.resolve(window.Plotly);
  if (plotlyPromise) return plotlyPromise;
  plotlyPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://cdn.plot.ly/plotly-2.35.2.min.js";
    script.async = true;
    script.onload = () => resolve(window.Plotly);
    script.onerror = () => reject(new Error("Could not load chart renderer."));
    document.head.appendChild(script);
  });
  return plotlyPromise;
}

export default function PlotlyChart({ spec, onPointClick = null }) {
  const containerRef = useRef(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!spec || !el) return;
    let active = true;

    loadPlotly()
      .then((Plotly) => {
        if (!active || !el) return;
        const styledData = (spec.data || []).map((trace, idx) => {
          const color = LEDGER_PALETTE[idx % LEDGER_PALETTE.length];
          if (trace.type === "pie") {
            return { ...trace, marker: { ...(trace.marker || {}), colors: LEDGER_PALETTE } };
          }
          if (trace.type === "scatter") {
            return {
              ...trace,
              line: { ...(trace.line || {}), color },
              marker: { ...(trace.marker || {}), color },
            };
          }
          return {
            ...trace,
            marker: { ...(trace.marker || {}), color },
          };
        });

        const layout = {
          ...(spec.layout || {}),
          template: "plotly_white",
          autosize: true,
          paper_bgcolor: "#ffffff",
          plot_bgcolor: "#ffffff",
          colorway: LEDGER_PALETTE,
          font: {
            family: "Instrument Sans, system-ui, sans-serif",
            size: 12,
            color: "#374151",
          },
          xaxis: {
            ...(spec.layout?.xaxis || {}),
            gridcolor: "#eceff3",
            linecolor: "#d1d5db",
            zerolinecolor: "#d1d5db",
          },
          yaxis: {
            ...(spec.layout?.yaxis || {}),
            gridcolor: "#eceff3",
            linecolor: "#d1d5db",
            zerolinecolor: "#d1d5db",
          },
          margin: { l: 52, r: 20, t: 44, b: 48 },
        };

        Plotly.newPlot(el, styledData, layout, {
          responsive: true,
          displaylogo: false,
          modeBarButtonsToRemove: ["lasso2d", "select2d"],
        }).then(() => {
          if (onPointClick && el.on) {
            el.on("plotly_click", (evt) => {
              const pt = evt?.points?.[0];
              const label = pt?.label ?? pt?.x;
              if (label !== undefined && label !== null && label !== "") {
                onPointClick(String(label));
              }
            });
          }
        });
      })
      .catch((err) => {
        if (active) setError(err.message);
      });

    return () => {
      active = false;
      if (window.Plotly && el) {
        window.Plotly.purge(el);
      }
    };
  }, [spec, onPointClick]);

  if (!spec) return null;
  if (error) {
    return <div className="chart-error">Chart unavailable: {error}</div>;
  }

  return (
    <div className="chart-card">
      <div ref={containerRef} style={{ width: "100%", minHeight: "320px" }} />
    </div>
  );
}
