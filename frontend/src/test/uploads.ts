import { createHash } from "node:crypto";
import { http, HttpResponse } from "msw";
import type { Shot } from "../capture/outbox.ts";
import { server } from "./server.ts";

export const CID = "c0000000-0000-4000-8000-000000000001";
let n = 0;
const uuid = () => `00000000-0000-4000-8000-${String(++n).padStart(12, "0")}`;

export function shot(over: Partial<Shot> = {}): Shot {
  const seq = over.seq ?? ++n;
  return {
    id: uuid(),
    owner: 1,
    ownerName: "Ada",
    sessionId: "5e550000-0000-4000-8000-000000000001",
    collectionId: CID,
    groupId: "9a000000-0000-4000-8000-000000000001",
    placeId: null,
    placePath: [],
    seq,
    takenAt: "2026-12-12T10:00:00.000Z",
    type: "image/jpeg",
    bytes: new Uint8Array([seq % 256, 1, 2, 3, 4, 5]).buffer,
    state: "waiting",
    ...over,
  };
}

export const sha = (b: ArrayBuffer) => createHash("sha256").update(Buffer.from(b)).digest("hex");
/** An empty code is an answer that is not ours: plain text, as a proxy sends. */
const err = (status: number, code: string) =>
  code === "" ? HttpResponse.text("nope", { status }) : HttpResponse.json({ error: { code, message: code } }, { status });

/** A stand-in for the upload routes. `me` is the cookie: who the server thinks is signed in. */
export function fakeUploads(me: number | null = 1) {
  const s = {
    me,
    offline: false,
    /** Answers the next calls with these errors (any route). */
    fail: [] as { status: number; code: string }[],
    /** The next photo is stored, then the answer is lost. */
    dropAnswer: 0,
    tamper: null as null | "sha" | "bytes",
    /** Like the server will: refuse a call whose header names someone other than the cookie. */
    strict: false,
    /** What /auth/me answers with instead of the person, e.g. 502. */
    meStatus: null as number | null,
    /** Every call is sent to a sign-in page on another site. */
    redirect: false,
    /** Every photo upload answers only after this many ms. */
    delayPhoto: 0,
    /** Every photo upload hangs. */
    hangAll: false,
    /** Runs once the photo is stored, before the answer goes out. */
    afterStored: null as null | (() => void),
    /** Photos whose upload never gets an answer. */
    hang: new Set<string>(),
    /** Photos that get one 503, then are taken. */
    failOnce: new Set<string>(),
    failFor: new Map<string, { status: number; code: string }>(), // always refuses this one photo, whichever request comes first
    /** Calls into these sessions (by id) always get this answer. */
    failSession: new Map<string, { status: number; code: string }>(),
    /** Every photo upload gets this. */
    failPhoto: null as null | { status: number; code: string },
    gate: null as null | Promise<void>,
    /** The call that waits for the gate. */
    gateAt: "session",
    photos: new Map<string, { sha: string; size: number; session: string; by: number }>(),
    stored: [] as string[],
    /** Photo id to the photo it replaces, for uploads that carried `replaces`. */
    replaced: new Map<string, string>(),
    /** Every photo request's query string, failed or not. */
    queries: [] as string[],
    /** A photo upload that names a photo to replace answers 422 bad_replaces. */
    badReplaces: false,
    sessions: new Set<string>(),
    calls: [] as string[],
  };
  const guard = async (request: Request, step: string) => {
    s.calls.push(step);
    if (s.redirect) return new HttpResponse(null, { status: 302, headers: { Location: "https://sso.example.com/login" } });
    if (s.offline) return HttpResponse.error();
    if (s.gate && step === s.gateAt) await s.gate;
    const f = s.fail.shift();
    if (f) return err(f.status, f.code);
    if (s.me === null) return err(401, "auth_required");
    const as = request.headers.get("x-whatsit-user");
    if (s.strict && as !== null && Number(as) !== s.me) return err(409, "wrong_person");
    return null;
  };
  server.use(
    http.get("/api/v1/auth/me", () => {
      if (s.meStatus !== null) return err(s.meStatus, "");
      if (s.redirect) return new HttpResponse(null, { status: 302, headers: { Location: "https://sso.example.com/login" } });
      return HttpResponse.json(s.me === null ? { state: "signed_out", user: null } : { state: "signed_in", user: { id: s.me, name: "x", email: null, is_admin: false } });
    }),
    http.put("/api/v1/sessions/:sid", async ({ request, params }) => {
      const bad = await guard(request, "session");
      if (bad) return bad;
      const f = s.failSession.get(String(params.sid));
      if (f) return err(f.status, f.code);
      s.sessions.add(String(params.sid));
      return HttpResponse.json({ id: params.sid });
    }),
    http.put("/api/v1/sessions/:sid/groups/:gid", async ({ request }) => {
      const bad = await guard(request, "group");
      return bad ?? HttpResponse.json({});
    }),
    http.put("/api/v1/sessions/:sid/photos/:pid", async ({ request, params }) => {
      s.queries.push(new URL(request.url).search);
      if (s.delayPhoto) await new Promise((r) => setTimeout(r, s.delayPhoto));
      if (s.hangAll || s.hang.has(String(params.pid))) {
        s.calls.push("photo");
        return new Promise<Response>(() => {});
      }
      const bad = await guard(request, "photo");
      if (bad) return bad;
      if (s.badReplaces && new URL(request.url).searchParams.get("replaces")) return err(422, "bad_replaces");
      const mine = s.failFor.get(String(params.pid));
      if (mine) return err(mine.status, mine.code);
      if (s.failPhoto) return err(s.failPhoto.status, s.failPhoto.code);
      if (s.failOnce.delete(String(params.pid))) return err(503, "homebox_unavailable");
      const bytes = await request.arrayBuffer();
      const id = String(params.pid);
      s.photos.set(id, { sha: sha(bytes), size: bytes.byteLength, session: String(params.sid), by: s.me! });
      s.stored.push(id);
      const old = new URL(request.url).searchParams.get("replaces");
      if (old) s.replaced.set(id, old);
      s.afterStored?.();
      if (s.dropAnswer > 0) {
        s.dropAnswer--;
        return HttpResponse.error();
      }
      const have = s.photos.get(id)!;
      return HttpResponse.json(
        { id, sha256: s.tamper === "sha" ? "0".repeat(64) : have.sha, bytes: s.tamper === "bytes" ? have.size - 1 : have.size },
        { status: 201 },
      );
    }),
  );
  return s;
}
