import { useState } from "react";
import { Button } from "./Button.tsx";

export interface Pick {
  id: string;
  name: string;
}

/**
 * Above the save bar while items are being chosen: the first item chosen is the one that stays, and the bar
 * says which. Names are text, never markup.
 */
export function MergeBar({ picks, onMerge, onDone }: { picks: Pick[]; onMerge: () => Promise<void>; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [first] = picks;
  async function press() {
    setBusy(true);
    setProblem(null);
    try {
      await onMerge();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  return (
    <div className="sure-bar merge-bar">
      <div className="save-line">
        <Button variant="primary" busy={busy} unavailable={picks.length < 2} onClick={() => void press()}>Merge {picks.length}</Button>
        <Button onClick={onDone}>Done</Button>
        <p aria-live="polite">{picks.length < 2 ? "Choose two or more items." : `Keeping ${first.name || "an unnamed item"}, the first you chose.`}</p>
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </div>
  );
}
