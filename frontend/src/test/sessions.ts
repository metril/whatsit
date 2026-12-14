import { http, HttpResponse } from "msw";
import type { Group, Photo, Session, SessionSummary } from "../api/types.ts";
import { CID } from "./uploads.ts";
import { fakeDrafts } from "./drafts.ts";
import { server } from "./server.ts";

export const SID = "5e550000-0000-4000-8000-000000000001";
const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

export function photo(n: number, over: Partial<Photo> = {}): Photo {
  return { id: uuid(n), group_id: "", state: "ready", width: 800, height: 600, taken_at: `2026-12-12T10:00:${String(n).padStart(2, "0")}Z`, taken_by: "Ada", ...over };
}
/** An item of photos, numbered by their ids. */
export function group(n: number, photos: number[], place: string[] = [], over: Partial<Photo> = {}): Group {
  return {
    id: `9a000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
    place_id: place.length ? `p${n}` : null,
    place_path: place,
    photos: photos.map((id) => photo(id, { group_id: `g${n}`, ...over })),
  };
}

/** A stand-in for the session routes. */
export function fakeSessions(groups: Group[] = [], init: Partial<Session> = {}) {
  const s = {
    /** The results routes: nothing found for anything until a test says so. */
    ai: fakeDrafts(),
    session: { id: SID, collection: { id: CID, name: "Home" }, created_by: "Ada", created_at: "2026-12-12T10:00:00Z", finished: false, groups, ai_mode: "continuous", ...init } as Session,
    summaries: [] as SessionSummary[],
    removed: new Set<string>(),
    calls: [] as { method: string; path: string; body?: unknown }[],
    /** Answers with this status and code instead (any session read). */
    fail: null as null | { status: number; code: string; message?: string } | "network",
    failWrites: null as null | { status: number; code: string },
    reads: 0,
    /** The shoot was deleted. */
    deleted: false,
    /** The next restore calls fail with a 503. */
    failRestore: 0,
  };
  const view = (): Session => ({
    ...s.session,
    groups: s.session.groups.map((g) => ({ ...g, photos: g.photos.filter((p) => !s.removed.has(p.id)) })).filter((g) => g.photos.length > 0),
  });
  const err = (f: { status: number; code: string; message?: string }) => HttpResponse.json({ error: { code: f.code, message: f.message ?? f.code } }, { status: f.status });
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    s.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const base = "/api/v1";
  server.use(
    http.get(`${base}/sessions`, () => HttpResponse.json(s.deleted ? [] : s.summaries)),
    http.get(`${base}/sessions/:sid`, () => {
      s.reads++;
      if (s.fail === "network") return HttpResponse.error();
      if (s.fail) return err(s.fail);
      return HttpResponse.json(view());
    }),
    http.patch(`${base}/sessions/:sid`, async ({ request }) => {
      await note(request, "session");
      s.session.finished = ((await request.clone().json()) as { finished: boolean }).finished;
      return HttpResponse.json(view());
    }),
    http.put(`${base}/sessions/:sid/ai-mode`, async ({ request }) => {
      await note(request, "ai-mode");
      s.session.ai_mode = ((await request.clone().json()) as { mode: "continuous" | "batch" }).mode;
      return HttpResponse.json(view());
    }),
    http.delete(`${base}/sessions/:sid`, async ({ request }) => {
      await note(request, "delete session");
      if (s.failWrites) return err(s.failWrites);
      s.deleted = true;
      return new HttpResponse(null, { status: 204 });
    }),
    http.patch(`${base}/sessions/:sid/groups/:gid`, async ({ request, params }) => {
      await note(request, `group ${String(params.gid)}`);
      if (s.failWrites) return err(s.failWrites);
      const body = (await request.clone().json()) as { place_id: string | null; place_path: string[] };
      const g = s.session.groups.find((x) => x.id === params.gid)!;
      g.place_id = body.place_id;
      g.place_path = body.place_path;
      return HttpResponse.json(g);
    }),
    http.delete(`${base}/photos/:pid`, async ({ request, params }) => {
      await note(request, `delete ${String(params.pid)}`);
      if (s.failWrites) return err(s.failWrites);
      s.removed.add(String(params.pid));
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${base}/photos/:pid/restore`, async ({ request, params }) => {
      await note(request, `restore ${String(params.pid)}`);
      if (s.failRestore > 0) {
        s.failRestore--;
        return err({ status: 503, code: "homebox_unavailable" });
      }
      s.removed.delete(String(params.pid));
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return s;
}

/** A line of Recent shoots. */
export function summary(n: number, over: Partial<SessionSummary> = {}): SessionSummary {
  return { id: `5e550000-0000-4000-8000-${String(n).padStart(12, "0")}`, created_by: "Ada", created_at: "2026-12-12T10:00:00Z", finished: false, photo_count: 1, cover_photo_id: null, to_review: 0, to_save: 0, to_print: 0, ...over };
}
