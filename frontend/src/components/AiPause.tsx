import { Link } from "react-router-dom";
import type { AiStatus } from "../api/types.ts";
import { NEEDS_A_PERSON } from "../lib/aiText.ts";
import { Notice } from "./Notice.tsx";

/** Why the AI is held, in the server's words, and who can fix it. */
export function AiPause({ pause, admin }: { pause: NonNullable<AiStatus["paused"]>; admin: boolean }) {
  return (
    <div className="ai-pause">
      <Notice>{pause.message}</Notice>
      {NEEDS_A_PERSON.has(pause.reason) && (admin ? <Link to="/settings">Open Settings</Link> : <p className="muted">Ask whoever runs whatsit.</p>)}
    </div>
  );
}
