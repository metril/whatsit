import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, loginUrl } from "../api/client.ts";
import { newId, outbox } from "../capture/outbox.ts";
import type { Meta } from "../capture/outbox.ts";
import { useOutbox } from "../capture/useOutbox.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { Notice } from "./Notice.tsx";

const photos = (n: number) => `${n} ${n === 1 ? "photo" : "photos"}`;

const REASON: Record<string, string> = {
  photo_conflict: "A different photo is already stored under this one's name.",
  photo_too_large: "This photo is over 50 MB.",
  empty_photo: "This photo is empty.",
  no_access: "You can't add photos to the collection it was taken in.",
};

function why(m: Meta) {
  return REASON[m.reason ?? ""] ?? "The server can't accept this photo.";
}

const when = (m: Meta) => new Date(m.takenAt).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

async function saveToPhone(m: Meta) {
  const shot = await outbox.take(m.id);
  if (!shot) return;
  const url = URL.createObjectURL(new Blob([shot.bytes], { type: shot.type || "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `photo-${m.takenAt.replace(/[^0-9A-Za-z]/g, "")}.${m.type.includes("png") ? "png" : m.type.includes("heic") ? "heic" : "jpg"}`;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function Refused({ shot }: { shot: Meta }) {
  const [saved, setSaved] = useState(false);
  const [asking, setAsking] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  async function save() {
    setFailure(null);
    try {
      await saveToPhone(shot);
      setSaved(true);
    } catch {
      setFailure("Couldn't save it. It is still on this phone.");
    }
  }
  return (
    <li className="outbox-item">
      <span>
        Photo from {when(shot)}. {why(shot)}
      </span>
      <span className="outbox-actions">
        <Button variant="quiet" onClick={() => void save()}>Save to phone</Button>
        <Button variant="quiet" onClick={() => setAsking(true)}>Remove</Button>
      </span>
      {saved && <span className="hint">Saved to your downloads. It is still here until you remove it.</span>}
      {failure && <span className="field-error">{failure}</span>}
      {asking && (
        <Dialog title="Remove this photo?" onClose={() => setAsking(false)}>
          <p>It hasn't been uploaded. Once removed it can't be brought back{saved ? "" : ", unless you save it to the phone first"}.</p>
          <div className="outbox-actions">
            <Button variant="danger" onClick={() => void outbox.remove(shot.id).then(() => setAsking(false))}>Remove</Button>
            <Button onClick={() => setAsking(false)}>Keep it</Button>
          </div>
        </Dialog>
      )}
    </li>
  );
}

/** Photos that had no access are sent to another collection together, as one new session. */
function NoAccess({ shots }: { shots: Meta[] }) {
  const collections = useQuery({ queryKey: ["collections"], queryFn: api.collections });
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const list = collections.data?.collections ?? [];
  async function go() {
    if (!pick) return;
    setBusy(true);
    setFailure(null);
    try {
      const bySession = new Map<string, string[]>();
      for (const s of shots) bySession.set(s.sessionId, [...(bySession.get(s.sessionId) ?? []), s.id]);
      for (const ids of bySession.values()) await outbox.move(ids, newId(), pick);
    } catch {
      setFailure("Couldn't move them. They are still on this phone.");
    }
    setBusy(false);
  }
  return (
    <li className="outbox-item">
      <span>{photos(shots.length)} can't go to the collection they were taken in. Choose another.</span>
      <span className="outbox-actions">
        <select aria-label="Collection" value={pick} onChange={(e) => setPick(e.target.value)} className="outbox-select">
          <option value="">Choose a collection</option>
          {list.map((c) => (
            <option key={c.id} value={c.id}>{c.name}</option>
          ))}
        </select>
        <Button busy={busy} unavailable={!pick} onClick={() => void go()}>Send there</Button>
      </span>
      {failure && <span className="field-error">{failure}</span>}
    </li>
  );
}

/** Shown while any photo is still on the phone. Never hides a photo that hasn't reached the server. */
export function OutboxBar() {
  const { count, others, blocked, refused } = useOutbox();
  if (count === 0 && others.length === 0) return null;
  const noAccess = refused.filter((m) => m.reason === "no_access");
  const other = refused.filter((m) => m.reason !== "no_access");
  const need: Record<string, string> = {
    offline: "Can't reach the server. They'll go on their own.",
    signed_out: "Sign in again to send them.",
    reconnect: "Homebox needs to be connected again to send them.",
    no_access: "Some of them need another collection.",
    server_full: "The server is out of space. They'll go when it has room.",
    insecure: "This address can't send photos. Open whatsit over https.",
  };
  return (
    <section className="outbox" aria-label="Photos on this phone">
      {count > 0 && (
        <div role="status" className="outbox-line">
          <strong>{photos(count)} still on this phone</strong>
          <span className="muted">{blocked ? need[blocked] : "Sending now."}</span>
          {blocked === "signed_out" && (
            <a className="btn" href={loginUrl(window.location.pathname)}>Sign in</a>
          )}
          {blocked === "reconnect" && (
            <Link className="btn" to="/connections">Reconnect</Link>
          )}
        </div>
      )}
      {others.map((o) => (
        <Notice key={o.name}>
          {photos(o.count)} belong to {o.name}. They'll upload when {o.name} signs in.
        </Notice>
      ))}
      {(noAccess.length > 0 || other.length > 0) && (
        <ul className="outbox-list">
          {noAccess.length > 0 && <NoAccess shots={noAccess} />}
          {other.map((m) => (
            <Refused key={m.id} shot={m} />
          ))}
        </ul>
      )}
    </section>
  );
}
