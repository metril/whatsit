import { useEffect, useState } from "react";
import type { Draft } from "../api/types.ts";
import { Button } from "./Button.tsx";

const count = (drafts: Draft[], state: Draft["state"]) => drafts.filter((d) => d.state === state).length;

interface Batch {
  total: number;
  /** Every draft of the batch has come to rest; a new approval starts a new batch. */
  over: boolean;
  pressed: boolean;
  /** Already saved when the batch began: they are not this batch's. */
  before: string[];
}

/**
 * Fixed at the bottom while anything is approved, saving or didn't save. Nothing leaves for Homebox
 * until its button is pressed. The one line that is read out says how it ended, once; progress is only shown.
 */
export function SaveBar({ drafts, onSave }: { drafts: Draft[]; onSave: () => Promise<void> }) {
  const approved = count(drafts, "approved");
  const saving = count(drafts, "saving");
  const failed = count(drafts, "save_failed");
  const active = approved + saving + failed;
  const savedIds = drafts.filter((d) => d.state === "saved").map((d) => d.id);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const fresh = (): Batch => ({ total: active, over: false, pressed: false, before: savedIds });
  useEffect(() => {
    if (batch && !batch.over && active === 0) setBatch({ ...batch, over: true });
    else if (batch?.over && active > 0) setBatch(fresh());
    else if (!batch && active > 0) setBatch(fresh()); // found already under way
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [batch, active]);

  const running = batch && !batch.over ? batch : null;
  // Only what reached Homebox during this batch: an item approved and then reopened is not "saved".
  const saved = batch ? savedIds.filter((id) => !batch.before.includes(id)).length : 0;
  const done = batch && active === 0 && saved > 0 ? saved : null;
  const total = Math.max(running?.total ?? 0, active);
  if (active === 0 && done === null && !problem) return null;

  async function press() {
    setProblem(null);
    setBatch((b) => ({ total: Math.max(b && !b.over ? b.total : 0, approved + failed), over: false, pressed: true, before: b && !b.over ? b.before : savedIds }));
    setBusy(true);
    try {
      await onSave();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }

  const working = saving > 0 || (running?.pressed === true && approved > 0 && !busy);
  const ended = !working && approved === 0;
  const line = done !== null ? `${done} saved to Homebox` : ended && failed > 0 ? `${failed} didn't save` : "";
  return (
    <div className="save-bar">
      <div className="save-line">
        {working && <p className="save-progress">Saving {Math.min(saved + 1, total)} of {total}…</p>}
        <p className="save-done" role="status" aria-live="polite">{line}</p>
        {!working && approved > 0 && (
          <>
            <Button variant="primary" busy={busy} onClick={() => void press()}>Save {approved} to Homebox</Button>
            {failed > 0 && <p className="save-failed"><span>{failed} didn't save</span></p>}
          </>
        )}
        {ended && failed > 0 && <Button variant="primary" busy={busy} onClick={() => void press()}>Try again</Button>}
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </div>
  );
}
