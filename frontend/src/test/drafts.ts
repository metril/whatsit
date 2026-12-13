import { http, HttpResponse } from "msw";
import type { Check, Draft, DraftEdit, GroupAi, GroupState, ItemHit, MergeIn, Tag, TargetIn } from "../api/types.ts";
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
    new_tags: [],
    notes: "",
    custom: {},
    dropped_custom: [],
    photo_id: null,
    box: null,
    checks: [] as Check[],
    state: "ready",
    revision: 1,
    approved_by: null,
    problem: null,
    crop: null,
    homebox_url: null,
    note: null,
    duplicates: [],
    sure: false,
    target_id: null,
    target_name: null,
    add_quantity: false,
    correcting: false,
    can_undo: false,
    auto: false,
    codes: [],
    ...over,
  };
}

export const groupAi = (state: GroupState, over: Partial<GroupAi> = {}): GroupAi => ({ state, message: null, stale: false, photos_read: 1, ...over });

/** A stand-in for the results routes. */
export function fakeDrafts() {
  const s = {
    groups: {} as Record<string, GroupAi>,
    drafts: [] as Draft[],
    /** When set, a patch keeps only these custom names, like the server. */
    configured: null as string[] | null,
    /** Answers with this status instead. */
    fail: null as null | number,
    /** Every results read waits for this. */
    hang: false,
    reads: 0,
    calls: [] as { method: string; path: string; body?: unknown }[],
    /** The recognise routes answer with this status. */
    recogniseStatus: 202,
    /** The collection's tags, for the picker. */
    tags: [] as Tag[],
    /** The next approve, skip or reopen answers with this instead. */
    refuse: null as null | { status: number; code: string; message: string },
    /** The next edit answers 409 draft_changed. */
    conflict: false,
    /** What the item search finds. */
    items: [] as ItemHit[],
    /** The next target call answers with this instead. */
    refuseTarget: null as null | { status: number; code: string; message: string },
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
  const find = (id: unknown) => s.drafts.find((d) => d.id === id)!;
  const err = (f: { status: number; code: string; message: string }) => HttpResponse.json({ error: { code: f.code, message: f.message } }, { status: f.status });
  const change = async (request: Request, id: unknown, what: string, apply: (d: Draft, body: Record<string, unknown>) => void) => {
    await note(request, `${what} ${String(id)}`);
    const body = (await request.clone().json()) as { revision: number } & Record<string, unknown>;
    if (s.refuse && what !== "patch") {
      const f = s.refuse;
      s.refuse = null;
      return err(f);
    }
    const d = find(id);
    if (s.conflict || d.revision !== body.revision) {
      s.conflict = false;
      return err({ status: 409, code: "draft_changed", message: "Someone changed this item. Look at it again." });
    }
    apply(d, body);
    d.revision++;
    return HttpResponse.json(structuredClone(d));
  };
  server.use(
    http.get(`${base}/sessions/:sid/tags`, () => HttpResponse.json(s.tags)),
    http.patch(`${base}/drafts/:did`, ({ request, params }) =>
      change(request, params.did, "patch", (d, body) => {
        const b = body as Partial<DraftEdit>;
        for (const k of ["name", "description", "manufacturer", "model_number", "serial_number", "size", "notes", "quantity"] as const) if (k in b) (d as unknown as Record<string, unknown>)[k] = b[k];
        if (b.custom) {
          const spelled = (k: string) => s.configured?.find((c) => c.toLowerCase() === k.toLowerCase());
          d.custom = s.configured ? Object.fromEntries(Object.entries(b.custom).filter(([k]) => spelled(k)).map(([k, v]) => [spelled(k)!, v])) : b.custom;
          d.dropped_custom = s.configured ? Object.keys(b.custom).filter((k) => !spelled(k)) : [];
        }
        if (b.new_tags) {
          d.new_tags = b.new_tags;
          d.checks = [...d.checks.filter((c) => c !== "new_tag"), ...(b.new_tags.length > 0 ? (["new_tag"] as Check[]) : [])];
        }
        if (b.dup_action === "different") {
          d.duplicates = [];
          d.checks = d.checks.filter((c) => c !== "duplicate");
        }
        if (b.tags) d.tags = b.tags.map((t) => s.tags.find((x) => x.id === t) ?? { id: t, name: t });
        if ("crop" in b) d.crop = b.crop ?? null;
        if (b.photo_id) {
          d.photo_id = b.photo_id;
          d.box = null;
          if (!("crop" in b)) d.crop = null;
        }
        if (b.size_action === "no_size") {
          d.size = "";
          d.checks = d.checks.filter((c) => c !== "size_needed" && c !== "size_unconfirmed");
        } else if (b.size_action === "confirm") d.checks = d.checks.filter((c) => c !== "size_unconfirmed");
        if (b.size) d.checks = d.checks.filter((c) => c !== "size_needed");
        d.state = "ready";
      }),
    ),
    http.post(`${base}/drafts/:did/approve`, ({ request, params }) => change(request, params.did, "approve", (d) => void (d.state = "approved"))),
    http.post(`${base}/drafts/:did/skip`, ({ request, params }) => change(request, params.did, "skip", (d) => void (d.state = "skipped"))),
    http.post(`${base}/drafts/:did/reopen`, ({ request, params }) => change(request, params.did, "reopen", (d) => void (d.state = "ready"))),
    http.post(`${base}/sessions/:sid/approve-sure`, async ({ request }) => {
      await note(request, "approve-sure");
      const sure = s.drafts.filter((d) => d.state === "ready" && d.sure);
      for (const d of sure) {
        d.state = "approved";
        d.revision++;
      }
      return HttpResponse.json({ approved: sure.length, left: s.drafts.filter((d) => d.state === "ready").length });
    }),
    http.post(`${base}/drafts/:did/target`, async ({ request, params }) => {
      await note(request, `target ${String(params.did)}`);
      const body = (await request.clone().json()) as TargetIn;
      if (s.refuseTarget) {
        const f = s.refuseTarget;
        s.refuseTarget = null;
        return err(f);
      }
      const d = find(params.did);
      d.target_id = body.item_id;
      d.target_name = s.items.find((i) => i.id === body.item_id)?.name ?? null;
      d.add_quantity = body.add_quantity;
      d.duplicates = [];
      d.checks = d.checks.filter((c) => c !== "duplicate");
      d.sure = false;
      d.revision++;
      return HttpResponse.json(structuredClone(d));
    }),
    http.post(`${base}/drafts/:did/correct`, async ({ request, params }) => {
      await note(request, `correct ${String(params.did)}`);
      const body = (await request.clone().json()) as { revision: number };
      const d = find(params.did);
      if (d.correcting) return err({ status: 409, code: "busy", message: "This item is already being corrected." });
      if (d.revision !== body.revision) return err({ status: 409, code: "draft_changed", message: "Someone changed this item. Look at it again." });
      d.correcting = true;
      d.revision++;
      return HttpResponse.json(structuredClone(d), { status: 202 });
    }),
    http.post(`${base}/sessions/:sid/merge`, async ({ request }) => {
      await note(request, "merge");
      const body = (await request.clone().json()) as MergeIn;
      const keep = find(body.keep.id);
      const gone = new Set(body.others.map((o) => o.id));
      s.drafts = s.drafts.filter((d) => !gone.has(d.id));
      keep.quantity += body.others.length;
      keep.revision++;
      return HttpResponse.json(structuredClone(keep));
    }),
    http.post(`${base}/drafts/:did/split`, async ({ request, params }) => {
      await note(request, `split ${String(params.did)}`);
      const d = find(params.did);
      const made = draft(d.group_id, `${d.name} (split)`, { quantity: 1, by: "person" });
      s.drafts.splice(s.drafts.indexOf(d) + 1, 0, made);
      return HttpResponse.json(made, { status: 201 });
    }),
    http.post(`${base}/drafts/:did/undo`, async ({ request, params }) => {
      await note(request, `undo ${String(params.did)}`);
      const d = find(params.did);
      d.state = "ready";
      d.can_undo = false;
      d.revision++;
      return HttpResponse.json(structuredClone(d));
    }),
    http.get(`${base}/sessions/:sid/items`, async ({ request }) => {
      const q = new URL(request.url).searchParams.get("q") ?? "";
      await note(request, `items ${q}`);
      return HttpResponse.json(s.items.filter((i) => i.name.toLowerCase().includes(q.toLowerCase())));
    }),
    http.post(`${base}/sessions/:sid/save`, async ({ request }) => {
      await note(request, "save");
      let queued = 0;
      for (const d of s.drafts) {
        if (d.state === "approved" || d.state === "save_failed") {
          d.state = "saving";
          queued++;
        }
      }
      return HttpResponse.json({ queued }, { status: 202 });
    }),
  );
  return s;
}
