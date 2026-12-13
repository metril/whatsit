import { http, HttpResponse } from "msw";
import type { Candidate, Tidy, TidyItem } from "../api/types.ts";
import { server } from "./server.ts";

export const CID = "c0000000-0000-4000-8000-000000000001";
export const TID = "t0000000-0000-4000-8000-000000000001";

export const candidate = (n: number, over: Partial<Candidate> = {}): Candidate => ({
  id: `i${n}`,
  name: `Thing ${n}`,
  place: ["Garage", "Shelf A"],
  score: 100 - n,
  reasons: ["No description"],
  ...over,
});

export const tidyItem = (n: number, over: Partial<TidyItem> = {}): TidyItem => ({
  id: `ti${n}`,
  item_id: `i${n}`,
  name: `Thing ${n}`,
  url: `https://homebox.example.com/item/i${n}`,
  revision: 2,
  state: "ready",
  suggestions: [
    { field: "description", now: null, value: "A red steel toolbox", reason: "Seen in the photo", sure: true, fills: true, changed: false },
    { field: "name", now: "Box", value: "Red toolbox", reason: "Clearer name", sure: true, fills: false, changed: false },
  ],
  tags: [
    { id: "g1", name: "tools", new: false, sure: true },
    { id: null, name: "red things", new: true, sure: true },
  ],
  place: { id: "p2", path: ["Garage", "Shelf B"], now: ["Garage", "Shelf A"], reason: "Other tools are here", changed: false },
  applied: [],
  problem: null,
  saved_at: null,
  reached: false,
  superseded: false,
  recovered: false,
  ...over,
});

export const tidy = (items: TidyItem[] = [tidyItem(1)], over: Partial<Tidy> = {}): Tidy => ({
  id: TID,
  collection_id: CID,
  photos: false,
  places: true,
  created_at: "2026-12-10T12:00:00Z",
  items,
  ...over,
});

export interface Failure {
  status: number;
  code: string;
  message: string;
  changes?: unknown[];
}
export interface FakeTidy {
  preview: Candidate[];
  total: number;
  capped?: boolean;
  tidy: Tidy;
  tidies: Tidy[];
  calls: { method: string; path: string; body: unknown }[];
  /** Answers for the next approve calls, in order. */
  approveFails: Failure[];
  undoFails: Failure[];
  confirmFails: Failure[];
  /** What a successful undo says besides done. */
  undoProblem: string | null;
}

/** An in-memory stand-in for the tidy routes. */
export function fakeTidy(items: TidyItem[] = [tidyItem(1)]): FakeTidy {
  const f: FakeTidy = { preview: [], total: 0, tidy: tidy(items), tidies: [], calls: [], approveFails: [], undoFails: [], confirmFails: [], undoProblem: null };
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    f.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const err = (e: Failure) => HttpResponse.json({ error: { code: e.code, message: e.message, changes: e.changes } }, { status: e.status });
  const find = (iid: unknown) => f.tidy.items.find((i) => i.id === iid)!;
  const base = "/api/v1";
  server.use(
    http.post(`${base}/collections/:cid/tidy/preview`, async ({ request }) => {
      await note(request, "preview");
      return HttpResponse.json({ items: f.preview, total: f.total || f.preview.length, capped: f.capped ?? false });
    }),
    http.post(`${base}/collections/:cid/tidy`, async ({ request }) => {
      await note(request, "start");
      return HttpResponse.json(structuredClone(f.tidy), { status: 201 });
    }),
    http.get(`${base}/collections/:cid/tidies`, () => HttpResponse.json(structuredClone(f.tidies))),
    http.get(`${base}/tidies/:tid`, () => HttpResponse.json(structuredClone(f.tidy))),
    http.get(`${base}/tidies/:tid/items/:iid`, ({ params }) => HttpResponse.json(structuredClone(find(params.iid)))),
    http.post(`${base}/tidies/:tid/items/:iid/approve`, async ({ request, params }) => {
      await note(request, "approve");
      const fail = f.approveFails.shift();
      const it = find(params.iid);
      if (fail?.status === 0) return HttpResponse.error();
      if (fail) {
        // Like the server: a refused or failed save lets the item go and moves the revision on.
        if (fail.status !== 409) it.revision += 1;
        return err(fail);
      }
      const body = f.calls.at(-1)!.body as { fields: string[]; tags: string[]; place: boolean };
      Object.assign(it, { state: "saved", revision: it.revision + 2, applied: [...body.fields, ...(body.tags.length ? ["tags"] : []), ...(body.place ? ["place"] : [])], saved_at: "2026-12-10T11:00:00Z" });
      return HttpResponse.json(structuredClone(it));
    }),
    http.post(`${base}/tidies/:tid/items/:iid/undo`, async ({ request, params }) => {
      await note(request, "undo");
      const fail = f.undoFails.shift();
      if (fail) return err(fail);
      const it = find(params.iid);
      Object.assign(it, { state: "undone", revision: it.revision + 1, problem: f.undoProblem });
      return HttpResponse.json(structuredClone(it));
    }),
    http.post(`${base}/tidies/:tid/items/:iid/confirm`, async ({ request, params }) => {
      await note(request, "confirm");
      const fail = f.confirmFails.shift();
      const it = find(params.iid);
      if (fail) {
        Object.assign(it, { reached: false });
        return err(fail);
      }
      Object.assign(it, { state: "saved", reached: false, revision: it.revision + 1, applied: ["name"], saved_at: "2026-12-10T11:00:00Z" });
      return HttpResponse.json(structuredClone(it));
    }),
    http.post(`${base}/tidies/:tid/items/:iid/dismiss`, async ({ request, params }) => {
      await note(request, "dismiss");
      const it = find(params.iid);
      Object.assign(it, { state: "dismissed", revision: it.revision + 1 });
      return HttpResponse.json(structuredClone(it));
    }),
    http.post(`${base}/tidies/:tid/items/:iid/again`, async ({ request, params }) => {
      await note(request, "again");
      const it = find(params.iid);
      Object.assign(it, { state: "queued", revision: it.revision + 1, suggestions: [], tags: [], place: null });
      return HttpResponse.json(structuredClone(it));
    }),
  );
  return f;
}
