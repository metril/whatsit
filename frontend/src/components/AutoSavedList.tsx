import { useRef, useState } from "react";
import type { Draft } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { useUndo } from "./useUndo.tsx";

/** What auto-save put into Homebox, each with Undo while nobody has changed the item there. */
export function AutoSavedList({ drafts, onUndone }: { drafts: Draft[]; onUndone: () => void }) {
  const autos = drafts.filter((d) => d.auto && d.state === "saved");
  const [said, setSaid] = useState("");
  const box = useRef<HTMLElement>(null);
  const { undo, busy, problem, dialog } = useUndo((d) => {
    setSaid(`${d.name} was taken back out of Homebox.`);
    onUndone();
    setTimeout(() => box.current?.focus()); // the row is going away: focus stays in the list
  });

  if (autos.length === 0 && !said) return null;
  return (
    <section className="auto-saved" aria-labelledby="auto-saved-h" tabIndex={-1} ref={box}>
      {autos.length > 0 && <h2 id="auto-saved-h">Auto-saved ({autos.length})</h2>}
      {autos.length > 0 && (
        <ul>
          {autos.map((d) => (
            <li key={d.id}>
              {d.homebox_url ? <a href={d.homebox_url} target="_blank" rel="noopener noreferrer">{d.name}</a> : <span>{d.name}</span>}
              {d.can_undo && <Button variant="quiet" busy={busy === d.id} aria-label={`Undo ${d.name}`} onClick={() => void undo(d)}>Undo</Button>}
            </li>
          ))}
        </ul>
      )}
      <p role="status" className={said ? "" : "sr-only"}>{said}</p>
      {problem && <p className="field-error" role="alert">{problem}</p>}
      {dialog}
    </section>
  );
}
