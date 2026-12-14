import { useState } from "react";
import type { AiMode } from "../api/types.ts";

/** The shoot's batch switch: photos are held until Finish or Read now. Either way is changed with one press. */
export function AiModeSwitch({ mode, onSet }: { mode: AiMode; onSet: (mode: AiMode) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const batch = mode === "batch";

  async function toggle() {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    setSaid("");
    try {
      await onSet(batch ? "continuous" : "batch");
      setSaid(batch ? "Batch AI is off." : "Batch AI is on.");
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }

  return (
    <div className="autosave">
      <button type="button" role="switch" aria-checked={batch} aria-describedby="ai-mode-hint" className="switch" aria-busy={busy || undefined} onClick={() => void toggle()}>
        <span className="switch-track" aria-hidden="true"><span /></span>
        Batch AI
      </button>
      <span className="muted" id="ai-mode-hint">Photos are read when you press Finish or Read now.</span>
      <p role="status" className="sr-only">{said}</p>
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </div>
  );
}
