import { useState } from "react";
import type { ReactNode } from "react";
import { pictureUrl } from "../api/client.ts";
import type { Photo } from "../api/types.ts";
import { Grease } from "./Film.tsx";

export const CANT_SHOW = "This photo can't be shown, but whatsit has kept it.";
export const REMOVED = "Removed after saving. Homebox has a copy.";
export const BEING_MADE = "The picture is still being made.";

/** A photo's picture, or a plain sentence saying why there isn't one. */
export function Picture({ photo, size, alt, polled = 0 }: { photo: Photo; size: "thumb" | "view"; alt: string; polled?: number }) {
  const [failedAt, setFailedAt] = useState<string | null>(null);
  const mark = `${photo.state}@${polled}`;
  const failed = failedAt === mark; // a new state, or a new poll, is tried afresh
  if (photo.purged) return <span className="picture-note">{REMOVED}</span>;
  if (photo.state === "unreadable") return <span className="picture-note">{CANT_SHOW}</span>;
  if (photo.state === "stored" || failed) return <span className="picture-note" role="status">{BEING_MADE}</span>;
  return <img className="picture" src={pictureUrl(photo.id, size)} alt={alt} loading="lazy" onError={() => setFailedAt(mark)} />;
}

export interface FrameProps {
  /** Counting from 1, in shooting order. */
  n: number;
  /** The first photo of the item. */
  photo: Photo;
  /** Photos in the item besides the first. */
  extra: number;
  /** Where it is, or null when no place was chosen. */
  place: string | null;
  selected: boolean;
  /** Only the selected frame is in the tab order; the arrow keys move between them. */
  tabbable: boolean;
  onSelect: () => void;
  onOpen: () => void;
  /** A tap or click opens the photo large. Where it is already shown beside the sheet, only Enter does. */
  openOnClick: boolean;
  /** When the list was last read: a thumbnail that failed to load is tried again after the next read. */
  polled?: number;
  /** What the AI found, shown under the frame. */
  result?: ReactNode;
  /** The id of that text, so a screen reader hears it with the frame. */
  describedBy?: string;
  /** While items are being chosen for a merge: a box beside the frame. */
  pick?: { checked: boolean; onChange: () => void };
}

/** One item on the contact sheet: a black film frame with its number, its place underneath, and "+2" for more photos. */
export function Frame({ n, photo, extra, place, selected, tabbable, onSelect, onOpen, openOnClick, polled = 0, result, describedBy, pick }: FrameProps) {
  const where = place ?? "No place yet";
  const [failedAt, setFailedAt] = useState<string | null>(null);
  const mark = `${photo.state}@${polled}`;
  const failed = failedAt === mark;
  // A few words over the frame: the whole sentence is said when the photo is opened.
  const note = photo.purged ? "Removed" : photo.state === "unreadable" ? "Can't be shown" : photo.state === "stored" || failed ? "Being made" : null;
  // What is written on the frame comes first and in the same order, so that the name always holds the visible words.
  const name = `Item ${n}${extra > 0 ? ` +${extra}` : ""}${note ? ` ${note}` : ""}, ${where}${extra > 0 ? `, ${extra + 1} photos` : ""}`;
  return (
    <li className="sheet-item" data-selected={selected || undefined}>
      <button
        type="button"
        className="film sheet-frame"
        data-frame={n}
        tabIndex={tabbable ? 0 : -1}
        aria-label={name}
        aria-describedby={describedBy}
        aria-current={selected || undefined}
        onFocus={onSelect}
        onKeyDown={(e) => {
          if (e.key !== "Enter") return;
          e.preventDefault(); // opens, whether or not a click would
          onSelect();
          onOpen();
        }}
        onClick={() => {
          onSelect();
          if (openOnClick) onOpen();
        }}
      >
        <span className="film-body sheet-picture">
          {!note && <img className="picture" src={pictureUrl(photo.id, "thumb")} alt="" loading="lazy" onError={() => setFailedAt(mark)} />}
        </span>
        <span className="film-caption">
          <span>{selected ? <Grease>{n}</Grease> : n}</span>
          {extra > 0 && <span>+{extra}</span>}
        </span>
        {note && (
          <>
            {" "}
            <span className="frame-note">{note}</span>
          </>
        )}
      </button>
      {pick && (
        <label className="frame-pick">
          <input type="checkbox" checked={pick.checked} onChange={pick.onChange} aria-label={`Select item ${n}`} />
        </label>
      )}
      {result}
      <p className={`sheet-place${place ? "" : " muted"}`}>{where}</p>
    </li>
  );
}
