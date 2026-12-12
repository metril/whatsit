import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { useAction } from "../lib/useAction.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { Notice } from "./Notice.tsx";

interface Props {
  dirty: boolean;
  /** True while a field holds something that can't be saved; Save stays off. */
  invalid?: boolean;
  /** Sentences shown in a confirmation before saving; empty means save straight away. */
  warnings?: string[];
  onSave: () => Promise<void>;
  /** Extra actions beside Save, such as Test. */
  actions?: ReactNode;
  /** Shown under the buttons, such as a test result. */
  after?: ReactNode;
  children: ReactNode;
}

/** One form that saves on its own and shows its own saving, saved and error states. */
export function SaveForm({ dirty, invalid, warnings = [], onSave, actions, after, children }: Props) {
  const { state, run } = useAction();
  const [confirming, setConfirming] = useState(false);

  async function save() {
    setConfirming(false);
    await run(onSave);
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!dirty || invalid || state.status === "busy") return;
    if (warnings.length > 0) setConfirming(true);
    else void save();
  }
  const busy = state.status === "busy";
  return (
    <form className="form" onSubmit={submit} noValidate>
      {children}
      <div className="row">
        <Button type="submit" variant="primary" busy={busy} unavailable={!dirty || invalid}>
          {busy ? "Saving…" : "Save"}
        </Button>
        {actions}
        <span className="state" role="status">{state.status === "done" && !dirty ? "Saved" : ""}</span>
      </div>
      {after}
      {state.status === "error" && <Notice tone="error">{state.message}</Notice>}
      {confirming && (
        <Dialog title="Change address?" onClose={() => setConfirming(false)}>
          {warnings.map((w) => <p key={w}>{w}</p>)}
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setConfirming(false)}>Cancel</Button>
            <Button variant="primary" onClick={() => void save()}>Change address</Button>
          </div>
        </Dialog>
      )}
    </form>
  );
}
