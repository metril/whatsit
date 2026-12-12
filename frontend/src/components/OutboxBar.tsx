import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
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
  if (!shot) throw new Error("The photo is not on this phone any more.");
  const url = URL.createObjectURL(new Blob([shot.bytes], { type: shot.type || "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `photo-${m.takenAt.replace(/[^0-9A-Za-z]/g, "")}.${m.type.includes("png") ? "png" : m.type.includes("heic") ? "heic" : "jpg"}`;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/**
 * What a person can do with photos the server won't take: save them, try them again, or remove them.
 * Whether a download really happened can't be known, so nothing here says it did.
 */
function Decide({ shots, again = true }: { shots: Meta[]; again?: boolean }) {
  const [saved, setSaved] = useState(false);
  const [asking, setAsking] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const many = shots.length > 1;
  async function save() {
    setFailure(null);
    try {
      for (const m of shots) await saveToPhone(m);
      setSaved(true);
    } catch {
      setFailure("Couldn't save it. It is still on this phone.");
    }
  }
  async function tryAgain() {
    setFailure(null);
    try {
      await outbox.retry(shots.map((m) => m.id));
    } catch {
      setFailure("Couldn't try again. It is still on this phone.");
    }
  }
  async function remove() {
    try {
      for (const m of shots) await outbox.remove(m.id);
      setAsking(false);
    } catch {
      setAsking(false);
      setFailure("Couldn't remove it. It is still on this phone.");
    }
  }
  return (
    <>
      <span className="outbox-actions">
        <Button variant="quiet" onClick={() => void save()}>Save to phone</Button>
        {again && <Button variant="quiet" onClick={() => void tryAgain()}>Try again</Button>}
        <Button variant="quiet" onClick={() => setAsking(true)}>Remove</Button>
      </span>
      {saved && <span className="hint">Check your downloads. {many ? "They are" : "It is"} still here until you remove {many ? "them" : "it"}.</span>}
      {failure && <span className="field-error">{failure}</span>}
      {asking && (
        <Dialog title={many ? "Remove these photos?" : "Remove this photo?"} onClose={() => setAsking(false)}>
          <p>
            {many ? "They haven't" : "It hasn't"} been uploaded. Once removed {many ? "they" : "it"} can't be brought back. Choose Save to phone first, and check your downloads, if you may want {many ? "them" : "it"}.
          </p>
          <div className="outbox-actions">
            <Button variant="danger" onClick={() => void remove()}>Remove</Button>
            <Button onClick={() => setAsking(false)}>Keep {many ? "them" : "it"}</Button>
          </div>
        </Dialog>
      )}
    </>
  );
}

function Refused({ shot }: { shot: Meta }) {
  return (
    <li className="outbox-item">
      <span>
        Photo from {when(shot)}. {why(shot)}
      </span>
      <Decide shots={[shot]} />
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
      {collections.isError ? (
        <span className="outbox-actions">
          <span className="field-error">The collections couldn't be loaded.</span>
          <Button variant="quiet" onClick={() => void collections.refetch()}>Retry</Button>
        </span>
      ) : collections.isSuccess && list.length === 0 ? (
        <span className="hint">There is no collection to choose. The photos stay here.</span>
      ) : (
        <span className="outbox-actions">
          <select aria-label="Collection" value={pick} onChange={(e) => setPick(e.target.value)} className="outbox-select">
            <option value="">Choose a collection</option>
            {list.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
          <Button busy={busy} unavailable={!pick} onClick={() => void go()}>Send there</Button>
        </span>
      )}
      {failure && <span className="field-error">{failure}</span>}
      <Decide shots={shots} again={false} />
    </li>
  );
}

const NEED: Record<string, string> = {
  offline: "Can't reach the server. They'll go on their own.",
  retrying: "The server isn't answering properly. Trying again.",
  signed_out: "Sign in again to send them.",
  reconnect: "Homebox needs to be connected again to send them.",
  no_access: "Some of them need another collection.",
  server_full: "The server is out of space. They'll go when it has room.",
  insecure: "This address can't send photos. Open whatsit over https.",
};

/** Shown while any photo is still on the phone. Never hides a photo that hasn't reached the server. */
export function OutboxBar({ me }: { me: number }) {
  const { count, refusedCount, others, blocked, unreadable, refused } = useOutbox(me);
  const had = useRef(false);
  useEffect(() => {
    if (count > 0) had.current = true;
  }, [count]);
  const noAccess = refused.filter((m) => m.reason === "no_access");
  const other = refused.filter((m) => m.reason !== "no_access");
  // The count itself is not announced (it changes with every photo): only what is wrong, and when all are sent.
  const announce = count === 0 && had.current ? "All photos sent." : blocked ? NEED[blocked] : "";
  const live = <div role="status" className="sr-only">{announce}</div>;
  if (count === 0 && others.length === 0 && !unreadable) return live;
  const waiting = count - refusedCount;
  return (
    <section className="outbox" aria-label="Photos on this phone">
      {live}
      {unreadable && (
        <Notice tone="error">
          This phone isn't keeping photos for later right now, and any already kept here can't be read. Each new photo has to reach the server straight away.
        </Notice>
      )}
      {count > 0 && (
        <div className="outbox-line">
          <strong>{photos(count)} still on this phone</strong>
          <span className="muted">{waiting === 0 ? "They need you to decide, below." : blocked ? NEED[blocked] : "Sending now."}</span>
          {blocked === "signed_out" && (
            <a className="btn" href={loginUrl(window.location.pathname)}>Sign in</a>
          )}
          {blocked === "reconnect" && (
            <Link className="btn" to="/connections">Reconnect</Link>
          )}
        </div>
      )}
      {others.map((o) => (
        <Notice key={o.id}>
          {photos(o.count)} {o.count === 1 ? "belongs" : "belong"} to {o.name}. {o.count === 1 ? "It'll" : "They'll"} upload when {o.name} signs in.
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
