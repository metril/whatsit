import { useRef, useState } from "react";
import type { Label, Print, Tape } from "../api/types.ts";
import { newId } from "../capture/outbox.ts";
import { tapeName } from "../lib/tape.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";

/**
 * Fixed at the bottom. Nothing prints until its button is pressed. One request id is kept from the
 * first press until a press succeeds, so a retry after a lost answer is the same print, never a second one.
 */
export function PrintBar({
  labels,
  tape,
  print,
  onPrint,
  onFit,
}: {
  labels: Label[];
  tape: Tape;
  print: Print | null;
  onPrint: (requestId: string) => Promise<void>;
  onFit: () => Promise<void>;
}) {
  const request = useRef<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const picked = labels.filter((l) => l.picked);
  const ready = picked.filter((l) => l.state === "ready" && !l.stale);
  const designing = picked.some((l) => l.state === "designing");
  const stale = picked.some((l) => l.state === "ready" && l.stale); // only ready ones are refitted
  const live = print?.state === "sending" || print?.state === "printing";
  const n = ready.length;
  const before = ready.filter((l) => l.printed).length;
  // A print that may have printed leaves its labels unmarked: ask before sending them again.
  const maybe = print?.state === "failed" && ready.some((l) => print.label_ids.includes(l.id) && !print.printed_ids.includes(l.id));
  const shown = problem ?? (print?.state === "failed" ? print.problem : null);

  async function go() {
    setAsking(false);
    setProblem(null);
    setBusy(true);
    request.current ??= newId();
    try {
      await onPrint(request.current);
      request.current = null;
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  async function fit() {
    setProblem(null);
    setBusy(true);
    try {
      await onFit();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  if (labels.length === 0) return null;
  return (
    <div className="save-bar print-bar">
      <div className="save-line">
        <p>{tapeName(tape)} tape</p>
        {stale && <Button onClick={() => void fit()} busy={busy}>Fit to the new tape</Button>}
        <Button variant="primary" busy={busy || live} unavailable={n === 0 || designing || stale} onClick={() => (before > 0 || maybe ? setAsking(true) : void go())}>
          Print {n} {n === 1 ? "label" : "labels"}
        </Button>
      </div>
      {live && <p>Printing…</p>}
      {designing && !live && <p>Waiting for the designs to finish.</p>}
      {shown && <p className="field-error" role="alert">{shown}</p>}
      {asking && (
        <Dialog title="Print these again?" onClose={() => setAsking(false)}>
          {maybe && <p>The label maker may have printed some of these. Check the label maker first.</p>}
          {before > 0 && <p>{before} of these {before === 1 ? "was" : "were"} printed already.</p>}
          {maybe && before === 0 && <p>{n} of these may be printed already.</p>}
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setAsking(false)}>Cancel</Button>
            <Button variant="primary" onClick={() => void go()}>Print again</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
