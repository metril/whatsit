import { useEffect, useRef } from "react";

export type Safety = "saving" | "kept" | "pending" | "lost" | "saved";

export interface Frame {
  key: string;
  url: string;
  /** Which item it belongs to, counting from 1. */
  item: number;
  safety: Safety;
  /** The item's group, so a name found by the AI can be shown under it. */
  groupId?: string;
  /** What the AI found, once it has. Plain text. */
  name?: string;
}

const NOTE: Record<Safety, string | null> = {
  saving: "Saving",
  kept: null,
  pending: "Not safe yet",
  lost: "Not kept",
  saved: "Saved to downloads",
};

/** The latest frames, oldest first, with a gap between items. A frame that isn't safe on the phone says so. */
export function Tray({ frames }: { frames: Frame[] }) {
  const end = useRef<HTMLLIElement>(null);
  const last = frames.at(-1)?.key;
  useEffect(() => {
    end.current?.scrollIntoView?.({ inline: "end", block: "nearest" });
  }, [last]);
  if (frames.length === 0) return <p className="tray-empty">Your photos appear here.</p>;
  return (
    <ol className="tray" aria-label="Photos so far">
      {frames.map((f, i) => {
        const note = NOTE[f.safety];
        const first = i === 0 || frames[i - 1].item !== f.item;
        return (
          <li key={f.key} className={`frame${first ? " frame-first" : ""}`} data-safety={f.safety} ref={i === frames.length - 1 ? end : undefined}>
            <img src={f.url} alt={`Item ${f.item}, photo ${frames.filter((x) => x.item === f.item).indexOf(f) + 1}`} />
            {note && <span className="frame-note">{note}</span>}
            {f.name && first && <span className="frame-name">{f.name}</span>}
          </li>
        );
      })}
    </ol>
  );
}
