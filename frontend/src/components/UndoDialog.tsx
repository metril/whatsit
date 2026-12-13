import type { UndoChange } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";

/** A value from Homebox, as plain text. */
const text = (v: unknown) => (v === null || v === undefined || v === "" ? "nothing" : typeof v === "string" ? v : JSON.stringify(v));
const label = (field: string) => field.replace(/_/g, " ");

/** Someone changed the item in Homebox after it was saved: say what, and ask before deleting it. */
export function UndoDialog({ name, changes, busy, problem, onDelete, onKeep, verb = "Delete anyway" }: { name: string; changes: UndoChange[]; busy: boolean; problem?: string | null; onDelete: () => void; onKeep: () => void; verb?: string }) {
  return (
    <Dialog title={`Changed in Homebox: ${name}`} onClose={onKeep}>
      <p>Changed in Homebox since saving: {changes.map((c) => label(c.field)).join(", ")}. {verb}?</p>
      <ul className="undo-changes">
        {changes.map((c) => (
          <li key={c.field}>
            <strong>{label(c.field)}</strong>
            {(c.saved !== undefined || c.now !== undefined) && <>: {text(c.saved)} → {text(c.now)}</>}
          </li>
        ))}
      </ul>
      {problem && <p className="field-error" role="alert">{problem}</p>}
      <div className="outbox-actions">
        <Button variant="danger" busy={busy} onClick={onDelete}>{verb}</Button>
        <Button data-autofocus onClick={onKeep}>Keep it</Button>
      </div>
    </Dialog>
  );
}
