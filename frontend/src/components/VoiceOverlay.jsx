import { useEffect, useRef, useState } from "react";
import { IconCheck, IconMic, IconX } from "./Icons";

function friendlySpeechError(code) {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone access is blocked. Click the lock icon in your browser address bar and allow Microphone.";
    case "audio-capture":
      return "No microphone was found on this device. Connect a mic and try again.";
    case "no-speech":
      return "No speech detected. Speak clearly close to the microphone and try again.";
    case "network":
      return "Speech service could not be reached. Check your internet connection or use Chrome/Edge.";
    case "language-not-supported":
      return "Voice language is not supported by this browser. Try English (US).";
    default:
      return "Could not capture voice right now. You can try again or type your question.";
  }
}

export default function VoiceOverlay({ onComplete, onCancel }) {
  const hasSpeechApi = Boolean(
    typeof window !== "undefined" && (window.SpeechRecognition || window.webkitSpeechRecognition)
  );
  const [transcript, setTranscript] = useState("");
  const [interim, setInterim] = useState("");
  const [error, setError] = useState(() =>
    hasSpeechApi ? null : "Voice typing works best in Google Chrome or Microsoft Edge."
  );
  const [status, setStatus] = useState(() => (hasSpeechApi ? "Listening..." : "Unavailable"));
  const [level, setLevel] = useState(0);

  const recognitionRef = useRef(null);
  const pulseTimerRef = useRef(null);
  const finalTextRef = useRef("");
  const userClosedRef = useRef(false);

  function stopRecognition() {
    userClosedRef.current = true;
    if (pulseTimerRef.current) {
      clearInterval(pulseTimerRef.current);
      pulseTimerRef.current = null;
    }
    if (recognitionRef.current) {
      try {
        recognitionRef.current.onend = null;
        recognitionRef.current.stop();
      } catch {
        // Ignore if already stopped
      }
      recognitionRef.current = null;
    }
  }

  useEffect(() => {
    let active = true;
    userClosedRef.current = false;
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

    if (!SpeechRecognition) {
      return undefined;
    }

    // Do NOT open a competing getUserMedia() stream simultaneously — on Windows Chrome/Edge
    // a second audio capture stream can conflict with SpeechRecognition and trigger "no-speech".
    // Drive the 3D orb with a smooth living wave + reactive bursts when words arrive.
    let phase = 0;
    pulseTimerRef.current = setInterval(() => {
      if (!active) return;
      phase += 0.22;
      setLevel((prev) => {
        const idleWave = 0.22 + (Math.sin(phase) + 1) * 0.14;
        return prev > idleWave ? Math.max(idleWave, prev * 0.86) : idleWave;
      });
    }, 60);

    const rec = new SpeechRecognition();
    rec.lang = navigator.language || "en-US";
    rec.interimResults = true;
    rec.continuous = true;
    rec.maxAlternatives = 1;

    rec.onstart = () => {
      if (active) setStatus("Listening — speak your question");
    };

    rec.onresult = (event) => {
      if (!active) return;
      setError(null);
      setStatus("Listening — hearing you clearly");
      setLevel(0.95);
      let finalChunk = finalTextRef.current;
      let interimChunk = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        const piece = result[0]?.transcript || "";
        if (result.isFinal) {
          finalChunk = `${finalChunk} ${piece}`.trim();
        } else {
          interimChunk += piece;
        }
      }
      finalTextRef.current = finalChunk;
      setTranscript(finalChunk);
      setInterim(interimChunk.trim());
    };

    rec.onerror = (event) => {
      if (!active) return;
      if (event.error === "aborted") return;
      if (event.error === "no-speech") {
        // Don't kill the session on a brief silence — let onend keep listening gently
        setStatus("Still listening — speak clearly near your laptop mic");
        return;
      }
      setError(friendlySpeechError(event.error));
      setStatus("Paused");
    };

    rec.onend = () => {
      if (!active || userClosedRef.current) return;
      // Auto-restart on brief silence so users can speak without clicking again
      try {
        rec.start();
      } catch {
        setStatus("Stopped");
      }
    };

    recognitionRef.current = rec;
    try {
      rec.start();
    } catch {
      queueMicrotask(() => {
        if (!active) return;
        setError("Could not start microphone. Please try clicking the mic button again.");
        setStatus("Paused");
      });
    }

    return () => {
      active = false;
      stopRecognition();
    };
  }, []);

  const combinedText = `${transcript} ${interim}`.trim();
  const orbScale = 1 + level * 0.24;
  const glowStrength = 0.28 + level * 0.55;
  const bars = Array.from({ length: 18 }, (_, i) => i);

  function handleDone() {
    stopRecognition();
    if (combinedText) {
      onComplete(combinedText);
    } else {
      onCancel();
    }
  }

  function handleClose() {
    stopRecognition();
    onCancel();
  }

  return (
    <div className="voice-backdrop" role="dialog" aria-modal="true" aria-label="Voice input">
      <div className="voice-card">
        <button type="button" className="icon-btn voice-close" onClick={handleClose} aria-label="Close voice input">
          <IconX size={18} />
        </button>

        <div className="voice-stage">
          <div className="voice-bars" aria-hidden="true">
            {bars.map((i) => {
              const angle = (i / bars.length) * 360;
              const wave = 10 + Math.round(level * (18 + ((i * 11) % 24)));
              return (
                <span
                  key={i}
                  className="voice-bar"
                  style={{
                    transform: `rotate(${angle}deg) translateY(-76px)`,
                    height: `${wave}px`,
                  }}
                />
              );
            })}
          </div>
          <div
            className="voice-orb"
            style={{
              transform: `scale(${orbScale})`,
              boxShadow: `0 0 ${34 + level * 44}px rgba(20, 184, 166, ${glowStrength}), inset -14px -18px 28px rgba(15, 23, 42, 0.45), inset 14px 16px 26px rgba(255, 255, 255, 0.55)`,
            }}
          >
            <div className="voice-orb-ring outer" />
            <div className="voice-orb-ring inner" />
            <div className="voice-orb-icon">
              <IconMic size={28} />
            </div>
          </div>
        </div>

        <div className="voice-status">{status}</div>

        <div className="voice-transcript">
          {combinedText ? (
            <>
              <span>{transcript}</span>
              {interim && <span className="voice-interim"> {interim}</span>}
            </>
          ) : (
            <span className="voice-placeholder">
              Try saying: “Show top 5 products by total sales”
            </span>
          )}
        </div>

        {error && <div className="error-box" style={{ width: "100%" }}>{error}</div>}

        <div className="voice-actions">
          <button type="button" className="btn-ghost" onClick={handleClose}>
            Cancel
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={!combinedText}
            onClick={handleDone}
          >
            <IconCheck size={15} />
            Use this question
          </button>
        </div>
      </div>
    </div>
  );
}
