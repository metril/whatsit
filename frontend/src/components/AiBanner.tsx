import { Link } from "react-router-dom";
import type { AiStatus } from "../api/types.ts";
import { NEEDS_A_PERSON, SERVICE_NAMES } from "../lib/aiText.ts";
import { Button } from "./Button.tsx";
import { Notice } from "./Notice.tsx";
import { WhatsSent } from "./WhatsSent.tsx";

/** The line above the sheet: how far reading has got, who reads, and why it is held if it is. */
export function AiBanner({
  status,
  read,
  total,
  failed,
  admin,
  unreadPhotos,
  unreadGroups,
  held = 0,
  onReadAll,
  onReadHeld,
}: {
  status: AiStatus | undefined;
  read: number;
  total: number;
  /** The results could not be fetched and none are known. */
  failed: boolean;
  admin: boolean;
  unreadPhotos: number;
  unreadGroups: number;
  /** Items a batch shoot is holding until Finish. */
  held?: number;
  onReadAll: () => void;
  onReadHeld?: () => void;
}) {
  const on = status?.on === true;
  const pause = status?.paused ?? null;
  return (
    <div className="ai-banner">
      {on && total > 0 && !failed && (
        <p className="ai-line">
          <strong>{read} of {total} read</strong>
          {status?.provider && <span>{SERVICE_NAMES[status.provider] ?? status.provider}</span>}
          <WhatsSent />
        </p>
      )}
      {pause && (
        <div className="ai-pause">
          <Notice>{pause.message}</Notice>
          {NEEDS_A_PERSON.has(pause.reason) && (admin ? <Link to="/settings">Open Settings</Link> : <p className="muted">Ask whoever runs whatsit.</p>)}
        </div>
      )}
      {failed && <p className="muted">Results can&apos;t be shown right now. They come back by themselves.</p>}
      {on && held > 0 && (
        <p className="ai-line">
          <strong>{held} {held === 1 ? "item" : "items"} waiting</strong>
          {onReadHeld && <Button onClick={onReadHeld}>Read now</Button>}
        </p>
      )}
      {on && unreadGroups >= 2 && <Button onClick={onReadAll}>Read {unreadPhotos} older photos</Button>}
      {/* Said once, when everything is read; empty (and so silent) while it is going on. */}
      <p className="sr-only" role="status" data-testid="read-all">{on && total > 0 && read === total ? `${total} of ${total} read` : ""}</p>
    </div>
  );
}
