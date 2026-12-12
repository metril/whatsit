import { useEffect, useState } from "react";
import type { Draft } from "../api/types.ts";
import { Button } from "./Button.tsx";

const count = (drafts: Draft[], state: Draft["state"]) => drafts.filter((d) => d.state === state).length;

/**
 * Fixed at the bottom while anything is approved, saving or didn't save. Nothing leaves for Homebox
 * until its button is pressed. The line that is read out is the finished one, once; progress is only shown.
 */
export function SaveBar({ drafts, onSave }: { drafts: Draft[]; onSave: () => Promise<void> }) {
  const approved = count(drafts, "approved");
  const saving = count(drafts, "saving");
  const failed = count(drafts, "save_failed");
  const active = approved + saving + failed;
  // `over`: every draft of the batch has come to rest; a new approval starts a new batch.
  const [batch, setBatch] = useState<{ total: number; over: boolean; pressed: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (batch && !batch.over && active === 0) setBatch({ ...batch, over: true });
    else if (batch?.over && active > 0) setBatch({ total: active, over: false, pressed: false });
    else if (!batch && active > 0) setBatch({ total: active, over: false, pressed: false }); // found already under way
  }, [batch, active]);

  const running = batch && !batch.over ? batch : null;
  const done = batch && active === 0 ? batch.total : null;
  const total = Math.max(running?.total ?? 0, active);
  if (active === 0 && done === null && !problem) return null;

  async function press() {
    setProblem(null);
    setBatch((b) => ({ total: Math.max(b && !b.over ? b.total : 0, approved + failed), over: false, pressed: true }));
    setBusy(true);
    try {
      await onSave();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }

  const working = saving > 0 || (running?.pressed === true && approved > 0 && !busy);
  return (
    <div className="save-bar">
      <div className="save-line">
        {working ? (
          <p className="save-progress">Saving {total - active} of {total}…</p>
        ) : approved > 0 ? (
          <Button variant="primary" busy={busy} onClick={() => void press()}>Save {approved} to Homebox</Button>
        ) : failed > 0 ? (
          <>
            <p className="save-failed"><span>{failed} didn't save</span></p>
            <span aria-hidden="true">·</span>
            <Button variant="primary" busy={busy} onClick={() => void press()}>Try again</Button>
          </>
        ) : null}
        {!working && approved > 0 && failed > 0 && <p className="save-failed"><span>{failed} didn't save</span></p>}
        <p className="save-done" role="status" aria-live="polite">{done !== null ? `${done} saved to Homebox` : ""}</p>
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </div>
  );
}
