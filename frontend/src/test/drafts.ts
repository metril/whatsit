import { http, HttpResponse } from "msw";
import type { Check, Draft, GroupAi, GroupState } from "../api/types.ts";
import { server } from "./server.ts";

export function draft(group: string, name: string, over: Partial<Draft> = {}): Draft {
  return {
    id: `d-${group}-${name}`,
    group_id: group,
    by: "ai",
    name,
    description: "",
    manufacturer: "",
    model_number: "",
    serial_number: "",
    size: "",
    quantity: 1,
    tags: [],
    notes: "",
    photo_id: null,
    box: null,
    checks: [] as Check[],
    ...over,
  };
}

export const groupAi = (state: GroupState, over: Partial<GroupAi> = {}): GroupAi => ({ state, message: null, stale: false, photos_read: 1, ...over });

/** A stand-in for the results routes. */
export function fakeDrafts() {
  const s = {
    groups: {} as Record<string, GroupAi>,
    drafts: [] as Draft[],
    /** Answers with this status instead. */
    fail: null as null | number,
    /** Every results read waits for this. */
    hang: false,
    reads: 0,
    calls: [] as { method: string; path: string; body?: unknown }[],
    /** The recognise routes answer with this status. */
    recogniseStatus: 202,
  };
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    s.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const base = "/api/v1";
  server.use(
    http.get(`${base}/sessions/:sid/drafts`, async () => {
      s.reads++;
      if (s.hang) return new Promise<Response>(() => {});
      if (s.fail) return HttpResponse.json({ error: { code: "server_error", message: "no" } }, { status: s.fail });
      return HttpResponse.json({ groups: s.groups, drafts: s.drafts });
    }),
    http.post(`${base}/groups/:gid/recognise`, async ({ request, params }) => {
      await note(request, `recognise ${String(params.gid)}`);
      if (s.recogniseStatus !== 202) return HttpResponse.json({ error: { code: "ai_off", message: "off" } }, { status: s.recogniseStatus });
      return new HttpResponse(null, { status: 202 });
    }),
    http.post(`${base}/sessions/:sid/recognise`, async ({ request }) => {
      await note(request, "recognise session");
      return new HttpResponse(null, { status: 202 });
    }),
    http.post(`${base}/groups/:gid/drafts`, async ({ request, params }) => {
      await note(request, `hand ${String(params.gid)}`);
      const body = (await request.clone().json()) as { name: string; quantity: number };
      const made = draft(String(params.gid), body.name, { by: "person", quantity: body.quantity });
      s.drafts.push(made);
      s.groups[String(params.gid)] = groupAi("done");
      return HttpResponse.json(made, { status: 201 });
    }),
  );
  return s;
}
