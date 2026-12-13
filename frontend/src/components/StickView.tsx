import { useEffect, useRef, useState } from "react";
import type { Label, Photo, Print } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { Picture } from "./Frame.tsx";

const SWIPE = 50;

/** Labels only know their photo's id: the files are there unless they were removed after saving. */
const photoOf = (l: Label): Photo => ({ id: l.photo_id ?? "", group_id: "", state: "ready", width: null, height: null, taken_at: "", taken_by: "", purged: l.photo_purged });

/**
 * Full screen, one picture at a time, in the order of the last print: what to stick each label on.
 * Only labels that have printed are shown, so while a print runs the list grows. A label that is no
 * longer in the list (its item was undone) is left out.
 */
export function StickView({ labels, print, onDone }: { labels: Label[]; print: Print | null; onDone: () => void }) {
  const byId = new Map(labels.map((l) => [l.id, l]));
  const printed = new Set(print?.printed_ids);
  const list = (print?.label_ids ?? []).filter((id) => printed.has(id)).flatMap((id) => byId.get(id) ?? []);
  const [at, setAt] = useState(0);
  const n = list.length;
  const i = Math.min(at, Math.max(0, n - 1));
  const go = (to: number) => setAt(Math.max(0, Math.min(n - 1, to)));
  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "ArrowRight") go(i + 1);
    else if (e.key === "ArrowLeft") go(i - 1);
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    const on = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);
  const start = useRef<{ x: number; y: number } | null>(null);
  const label = list[i];
  const said = label ? `Label ${i + 1} of ${n}: ${label.name}` : print?.state === "failed" ? "Nothing printed." : "Waiting for the first label to print.";
  return (
    <Dialog title={label?.name ?? "Stick the labels on"} onClose={onDone} full>
      <div
        className="stick-stage"
        data-testid="stick-stage"
        onTouchStart={(e) => (start.current = { x: e.touches[0].clientX, y: e.touches[0].clientY })}
        onTouchEnd={(e) => {
          const from = start.current;
          start.current = null;
          if (!from) return;
          const dx = e.changedTouches[0].clientX - from.x;
          const dy = e.changedTouches[0].clientY - from.y;
          if (Math.abs(dx) >= SWIPE && Math.abs(dx) > Math.abs(dy)) go(dx < 0 ? i + 1 : i - 1);
        }}
      >
        {label ? (
          <figure className="stick-shot" key={label.id}>
            <div className="stick-slot">
              {label.photo_id ? <Picture photo={photoOf(label)} size="view" alt={label.name} crop={label.crop} /> : <p className="stick-name" aria-hidden="true">{label.name}</p>}
            </div>
            <figcaption className="stick-count" aria-hidden="true">Label {i + 1} of {n}</figcaption>
          </figure>
        ) : (
          <p className="lede" aria-hidden="true">{said}</p>
        )}
        <p className="sr-only" role="status">{said}</p>
      </div>
      <div className="stick-bar">
        <Button unavailable={i === 0} onClick={() => go(i - 1)}>Back</Button>
        <Button variant="primary" data-autofocus unavailable={i >= n - 1} onClick={() => go(i + 1)}>Next</Button>
        <Button onClick={onDone}>Done</Button>
      </div>
    </Dialog>
  );
}
