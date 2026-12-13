import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api/client.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/**
 * The session's auto-save switch. Off to start with; turning it on asks once, because what it saves
 * goes to Homebox under the key of whoever turned it on. Turning it off never asks.
 */
export function AutoSaveSwitch({ auto, onSet }: { auto: { by: string; at: string } | null; onSet: (on: boolean) => Promise<void> }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ text: string; reconnect: boolean } | null>(null);
  const [said, setSaid] = useState("");

  async function set(on: boolean) {
    setBusy(true);
    setProblem(null);
    setSaid("");
    try {
      await onSet(on);
      setSaid(on ? "Auto-save is on." : "Auto-save is off.");
    } catch (e) {
      setProblem({ text: e instanceof Error ? e.message : "That didn't work. Try again.", reconnect: e instanceof ApiError && e.code === "homebox_reconnect" });
    }
    setAsking(false);
    setBusy(false);
  }

  return (
    <div className="autosave">
      <button type="button" role="switch" aria-checked={auto !== null} className="switch" aria-busy={busy || undefined} onClick={() => (busy ? undefined : auto ? void set(false) : setAsking(true))}>
        <span className="switch-track" aria-hidden="true"><span /></span>
        Auto-save
      </button>
      {auto && <span className="muted">Auto-save on · switched on by {auto.by} · since {when(auto.at)}</span>}
      <p role="status" className="sr-only">{said}</p>
      {problem && (
        <p className="field-error" role="alert">
          {problem.text} {problem.reconnect && <Link to="/connections">Reconnect Homebox</Link>}
        </p>
      )}
      {asking && (
        <Dialog title="Turn on auto-save?" onClose={() => setAsking(false)}>
          <p>Save sure items to Homebox by themselves, under your Homebox key? You can undo each one.</p>
          <div className="outbox-actions">
            <Button variant="primary" busy={busy} onClick={() => void set(true)}>Turn on</Button>
            <Button onClick={() => setAsking(false)}>Not now</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
