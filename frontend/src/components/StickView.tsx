import { useEffect, useRef, useState, type CSSProperties } from "react";
import { pictureUrl } from "../api/client.ts";
import type { Box, Label, Print } from "../api/types.ts";
import { Button } from "./Button.tsx";

const SWIPE = 50;

/** The item's crop of its photo, as on the sheet; the whole photo when there is no crop. */
function cropped(crop: Box | null): CSSProperties {
  if (!crop) return {};
  const [x, y, w, h] = crop;
  const pct = (n: number) => `${Math.max(0, Math.min(100, n * 100))}%`;
  return { objectViewBox: `inset(${pct(y)} ${pct(1 - x - w)} ${pct(1 - y - h)} ${pct(x)})` } as CSSProperties;
}

function Shot({ label }: { label: Label }) {
  const [failed, setFailed] = useState(false);
  if (!label.photo_id || failed) return <p className="stick-name" aria-hidden="true">{label.name}</p>;
  return <img className="stick-picture" style={cropped(label.crop)} src={pictureUrl(label.photo_id, "view")} alt={label.name} onError={() => setFailed(true)} />;
}

/**
 * Full screen, one picture at a time, in the order of the last print: what to stick each label on.
 * Only labels that have printed are shown, so while a print runs the list grows.
 */
export function StickView({ labels, print, onDone }: { labels: Label[]; print: Print | null; onDone: () => void }) {
  const byId = new Map(labels.map((l) => [l.id, l]));
  const printed = new Set(print?.printed_ids);
  const list = (print?.label_ids ?? []).filter((id) => printed.has(id)).flatMap((id) => byId.get(id) ?? []);
  const [at, setAt] = useState(0);
  const i = Math.min(at, Math.max(0, list.length - 1));
  const n = list.length;
  const go = (to: number) => setAt(Math.max(0, Math.min(n - 1, to)));
  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "ArrowRight") go(i + 1);
    else if (e.key === "ArrowLeft") go(i - 1);
    else if (e.key === "Escape") onDone();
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
  return (
    <div className="stick" role="dialog" aria-modal="true" aria-label="Stick the labels on">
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
            <Shot label={label} />
            <figcaption>
              <h2>{label.name}</h2>
              <p className="muted" role="status">Label {i + 1} of {n}</p>
            </figcaption>
          </figure>
        ) : (
          <p className="lede" role="status">{print?.state === "failed" ? "Nothing printed." : "Waiting for the first label to print."}</p>
        )}
      </div>
      <div className="stick-bar">
        <Button unavailable={i === 0} onClick={() => go(i - 1)}>Back</Button>
        <Button variant="primary" unavailable={i >= n - 1} onClick={() => go(i + 1)}>Next</Button>
        <Button onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}
