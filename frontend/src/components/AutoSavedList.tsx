import { useRef, useState } from "react";
import { api, ApiError } from "../api/client.ts";
import type { Draft, UndoChange } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { UndoDialog } from "./UndoDialog.tsx";

/** What auto-save put into Homebox, each with Undo while nobody has changed the item there. */
export function AutoSavedList({ drafts, onUndone }: { drafts: Draft[]; onUndone: () => void }) {
  const autos = drafts.filter((d) => d.auto && d.state === "saved");
  const [busy, setBusy] = useState<string | null>(null);
  const [ask, setAsk] = useState<{ draft: Draft; changes: UndoChange[] } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const box = useRef<HTMLElement>(null);

  async function run(d: Draft, anyway: boolean) {
    setBusy(d.id);
    setProblem(null);
    try {
      await api.undo(d.id, d.revision, anyway);
      setAsk(null);
      setSaid(`${d.name} was taken back out of Homebox.`);
      onUndone();
      setTimeout(() => box.current?.focus()); // the row is going away: focus stays in the list
    } catch (e) {
      if (e instanceof ApiError && e.code === "item_changed" && !anyway) setAsk({ draft: d, changes: e.changes ?? [] });
      else {
        setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
        if (!anyway) setAsk(null);
      }
    }
    setBusy(null);
  }

  if (autos.length === 0 && !said) return null;
  return (
    <section className="auto-saved" aria-labelledby="auto-saved-h" tabIndex={-1} ref={box}>
      {autos.length > 0 && <h2 id="auto-saved-h">Auto-saved ({autos.length})</h2>}
      {autos.length > 0 && (
        <ul>
          {autos.map((d) => (
            <li key={d.id}>
              {d.homebox_url ? <a href={d.homebox_url} target="_blank" rel="noopener noreferrer">{d.name}</a> : <span>{d.name}</span>}
              {d.can_undo && <Button variant="quiet" busy={busy === d.id} aria-label={`Undo ${d.name}`} onClick={() => void run(d, false)}>Undo</Button>}
            </li>
          ))}
        </ul>
      )}
      <p role="status" className={said ? "" : "sr-only"}>{said}</p>
      {problem && !ask && <p className="field-error" role="alert">{problem}</p>}
      {ask && <UndoDialog name={ask.draft.name} changes={ask.changes} busy={busy === ask.draft.id} problem={problem} onDelete={() => void run(ask.draft, true)} onKeep={() => (setAsk(null), setProblem(null))} />}
    </section>
  );
}
