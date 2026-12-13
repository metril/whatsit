import { ApiError, upload } from "../api/client.ts";
import type { Shot } from "./outbox.ts";

export type Outcome =
  | { ok: true }
  | { ok: false; kind: "retry"; offline?: boolean }
  | { ok: false; kind: "signed_out" | "reconnect" | "server_full" | "insecure" | "person" }
  | { ok: false; kind: "no_access"; scope: "session" | "photo" }
  | { ok: false; kind: "refused"; reason: string };

export type Who = "same" | "other" | "signed_out" | "offline" | "unknown";

/** Sessions and groups the server has confirmed in this run, shared by photos sent together. */
export interface Ensured {
  sessions: Map<string, Promise<void>>;
  groups: Map<string, Promise<void>>;
}
export const ensured = (): Ensured => ({ sessions: new Map(), groups: new Map() });

export async function whoIs(owner: number, signal?: AbortSignal): Promise<Who> {
  try {
    const me = await upload.who(signal);
    if (me.state !== "signed_in" || !me.user) return "signed_out";
    return me.user.id === owner ? "same" : "other";
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return "signed_out"; // sent to a sign-in page
    // No answer, or a proxy with nothing behind it. A timeout is not "offline", but is just as unanswered.
    return e instanceof ApiError && (e.status === 0 || e.status === 502 || e.status === 504) && e.code !== "aborted" ? "offline" : "unknown";
  }
}

/** The phone works the checksum out itself: a receipt is only believed if it matches. */
export async function digest(bytes: ArrayBuffer): Promise<string | null> {
  // crypto.subtle exists only on https (and localhost): the photo stays where it is, unconfirmed.
  if (typeof crypto === "undefined" || !crypto.subtle) return null;
  const out = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return [...out].map((b) => b.toString(16).padStart(2, "0")).join("");
}

class Step extends Error {
  outcome: Outcome;
  constructor(outcome: Outcome) {
    super("step");
    this.outcome = outcome;
  }
}

function classify(e: unknown, step: "session" | "group" | "photo"): Outcome {
  if (!(e instanceof ApiError)) return { ok: false, kind: "retry" };
  const { status, code } = e;
  if (code === "aborted" || code === "timeout") return { ok: false, kind: "retry" };
  if (status === 0 || status === 502 || status === 504) return { ok: false, kind: "retry", offline: true }; // no answer, or a proxy with nothing behind it
  if (status === 401) return { ok: false, kind: "signed_out" };
  if (code === "wrong_person") return { ok: false, kind: "person" };
  if (code === "homebox_reconnect") return { ok: false, kind: "reconnect" };
  if (code === "server_full" || status === 507) return { ok: false, kind: "server_full" };
  // A plain 404, 413 or 422 (code "error": no JSON from us) is a proxy or something in the way, not our server's answer.
  if (code === "not_found" || code === "session_conflict") return { ok: false, kind: "no_access", scope: step === "photo" ? "photo" : "session" };
  if (code === "photo_conflict" || code === "photo_too_large" || code === "empty_photo" || ((status === 413 || status === 422) && code !== "error")) {
    return { ok: false, kind: "refused", reason: code };
  }
  return { ok: false, kind: "retry" }; // 429, 5xx, upload_incomplete, 503 homebox_unavailable, anything unknown
}

/**
 * Session, group, photo, then check the receipt against the bytes. `ok` means the server holds exactly
 * these bytes. Whatever else happens, the photo is untouched: this never deletes anything.
 */
export async function sendShot(shot: Shot, ctx: { signal?: AbortSignal; ensured?: Ensured; direct?: boolean } = {}): Promise<Outcome> {
  const { signal } = ctx;
  const cache = ctx.ensured ?? ensured();
  const local = await digest(shot.bytes);
  if (local === null) return { ok: false, kind: "insecure" };
  if (ctx.direct) {
    const who = await whoIs(shot.owner, signal);
    if (who !== "same") return { ok: false, kind: who === "other" ? "person" : "retry", offline: who === "offline" };
  }
  const once = (map: Map<string, Promise<void>>, key: string, make: () => Promise<void>) => {
    let p = map.get(key);
    if (!p) {
      p = make();
      map.set(key, p);
      p.catch(() => map.delete(key)); // a failed step is tried again, not remembered
    }
    return p;
  };
  const ensure = async () => {
    try {
      await once(cache.sessions, shot.sessionId, async () => {
        await upload.session(shot.owner, shot.sessionId, shot.collectionId, signal);
      });
    } catch (e) {
      throw new Step(classify(e, "session"));
    }
    try {
      await once(cache.groups, shot.groupId, async () => {
        await upload.group(shot.owner, shot.sessionId, shot.groupId, { place_id: shot.placeId, place_path: shot.placePath }, signal);
      });
    } catch (e) {
      throw new Step(classify(e, "group"));
    }
  };
  const send = (replaces?: string) =>
    upload.photo(shot.owner, shot.sessionId, shot.id, { group: shot.groupId, takenAt: shot.takenAt, seq: shot.seq, replaces }, shot.bytes, shot.type, signal);
  // A photo to replace that the server won't take (it is gone already) must not strand a good new photo: it goes as an added one.
  const put = async () => {
    try {
      return await send(shot.replaces);
    } catch (e) {
      if (shot.replaces && e instanceof ApiError && e.code === "bad_replaces") return send();
      throw e;
    }
  };
  try {
    await ensure();
    let receipt;
    try {
      receipt = await put();
    } catch (e) {
      if (!(e instanceof ApiError && e.code === "group_missing")) throw e;
      cache.sessions.delete(shot.sessionId); // the server lost the group: send it again, then once more
      cache.groups.delete(shot.groupId);
      await ensure();
      receipt = await put();
    }
    if (receipt.id !== shot.id || receipt.bytes !== shot.bytes.byteLength || String(receipt.sha256).toLowerCase() !== local) {
      return { ok: false, kind: "retry" }; // wrong or cut off: it counts as a failed try
    }
    return { ok: true };
  } catch (e) {
    if (e instanceof Step) return e.outcome;
    return classify(e, "photo");
  }
}
