import { useState } from "react";
import type { ReactNode } from "react";
import { api, ApiError } from "../api/client.ts";
import type { Draft, UndoChange } from "../api/types.ts";
import { UndoDialog } from "./UndoDialog.tsx";

/**
 * Takes a saved item back out of Homebox. When someone changed it there, the dialog says what and
 * asks before deleting it. `dialog` is to be rendered by the caller.
 */
export function useUndo(onUndone: (d: Draft) => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [ask, setAsk] = useState<{ draft: Draft; changes: UndoChange[] } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function undo(d: Draft, anyway = false) {
    if (busy) return;
    setBusy(d.id);
    setProblem(null);
    try {
      await api.undo(d.id, d.revision, anyway);
      setAsk(null);
      onUndone(d);
    } catch (e) {
      if (e instanceof ApiError && e.code === "item_changed" && !anyway) setAsk({ draft: d, changes: e.changes ?? [] });
      else {
        if (e instanceof ApiError && e.code === "undo_incomplete") onUndone(d); // the old Undo button goes
        setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
        if (!anyway) setAsk(null);
      }
    }
    setBusy(null);
  }
  const dialog: ReactNode = ask && (
    <UndoDialog name={ask.draft.name} changes={ask.changes} busy={busy === ask.draft.id} problem={problem} onDelete={() => void undo(ask.draft, true)} onKeep={() => (setAsk(null), setProblem(null))} />
  );
  return { undo, busy, problem: ask ? null : problem, dialog };
}
