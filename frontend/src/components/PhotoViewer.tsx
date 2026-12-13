import { useRef } from "react";
import type { KeyboardEvent, ReactNode, TouchEvent } from "react";
import type { Draft, Photo } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { BoxedPicture } from "./FrameResult.tsx";

/** A photo in shooting order, with the item it belongs to. */
export interface Shown {
  photo: Photo;
  /** The item's number, counting from 1. */
  item: number;
  /** This photo's place within its item, counting from 1, and how many the item has. */
  nth: number;
  of: number;
  place: string | null;
}

const SWIPE_PX = 50;

/** One photo large, with Remove and Move. Arrow keys and swiping go to the next or the one before; Escape closes. */
export function PhotoViewer({
  shown,
  index,
  onIndex,
  onClose,
  onRemove,
  onMove,
  onRetake,
  polled,
  drafts,
  aside,
  small,
}: {
  shown: Shown[];
  index: number;
  onIndex: (i: number) => void;
  onClose: () => void;
  onRemove: (s: Shown) => void;
  onMove: (s: Shown) => void;
  /** Shoot this photo again: the new one stands in for it once the server has it. */
  onRetake?: (s: Shown) => void;
  polled?: number;
  /** What was found in the item this photo belongs to: its boxes are drawn on the photo. */
  drafts?: (s: Shown) => Draft[];
  /** What the AI says about the item, shown under the photo. */
  aside?: (s: Shown) => ReactNode;
  /** The photo is shown smaller, to leave room for an editor under it. */
  small?: (s: Shown) => boolean;
}) {
  const here = shown[index];
  const start = useRef<{ x: number; y: number } | null>(null);
  if (!here) return null;
  const step = (by: number) => {
    const next = index + by;
    if (next >= 0 && next < shown.length) onIndex(next);
  };
  const onKey = (e: KeyboardEvent) => {
    // Arrow keys belong to a field's caret and to the crop box, not to the viewer.
    if (e.defaultPrevented || (e.target as HTMLElement).closest("input, textarea, select, [role=group]")) return;
    if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "ArrowRight") step(1);
    else return;
    e.preventDefault();
  };
  const onTouchStart = (e: TouchEvent) => {
    const t = e.touches[0];
    start.current = t ? { x: t.clientX, y: t.clientY } : null;
  };
  const onTouchEnd = (e: TouchEvent) => {
    const from = start.current;
    const t = e.changedTouches[0];
    start.current = null;
    if (!from || !t) return;
    const dx = t.clientX - from.x;
    if (Math.abs(dx) >= SWIPE_PX && Math.abs(dx) > Math.abs(t.clientY - from.y) * 1.5) step(dx < 0 ? 1 : -1);
  };
  const label = `Item ${here.item}, photo ${here.nth} of ${here.of}`;
  return (
    <Dialog title={label} onClose={onClose} tall>
      <div className="viewer" onKeyDown={onKey}>
        <div className={`viewer-stage${small?.(here) ? " viewer-stage-small" : ""}`} onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
          <BoxedPicture key={here.photo.id} polled={polled} photo={here.photo} drafts={drafts?.(here) ?? []} size="view" alt={`${label}${here.place ? `, ${here.place}` : ""}`} />
        </div>
        <p className="viewer-place">{here.place ?? "No place yet"}</p>
        {aside && <div className="viewer-aside">{aside(here)}</div>}
        <p className="viewer-count muted" aria-live="polite">{index + 1} of {shown.length}</p>
        <div className="viewer-actions">
          <Button onClick={() => step(-1)} unavailable={index === 0} aria-label="Previous photo">←</Button>
          <Button onClick={() => step(1)} unavailable={index === shown.length - 1} aria-label="Next photo">→</Button>
          <Button onClick={() => onMove(here)}>Move to another place</Button>
          {onRetake && !here.photo.purged && <Button onClick={() => onRetake(here)}>Retake</Button>}
          <Button variant="danger" onClick={() => onRemove(here)}>Remove photo</Button>
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </Dialog>
  );
}
