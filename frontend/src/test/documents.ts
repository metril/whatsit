import { http, HttpResponse } from "msw";
import type { DocChoices, DocLine, DocReceipt, DocSummary, ItemHit } from "../api/types.ts";
import { server } from "./server.ts";

export const RID = "r0000000-0000-4000-8000-000000000001";
export const CID = "c0000000-0000-4000-8000-000000000001";

export const choices = (over: Partial<DocChoices> = {}): DocChoices => ({
  connected: true,
  collection_id: CID,
  tag_ids: [1],
  type_ids: [],
  tags: [{ id: 1, name: "receipt" }, { id: 2, name: "manual" }],
  types: [{ id: 7, name: "Invoice" }],
  checked_at: null,
  problem: null,
  unreachable: false,
  ...over,
});

export const line = (n: number, over: Partial<DocLine> = {}): DocLine => ({
  id: `l${n}`,
  text: `Line ${n}`,
  quantity: 1,
  unit_price: 12.5,
  item: { id: `i${n}`, name: `Item ${n}` },
  reason: "Same name",
  proposals: [],
  shared: false,
  state: "waiting",
  problem: null,
  ...over,
});

export const receipt = (over: Partial<DocReceipt> = {}): DocReceipt => ({
  id: RID,
  doc_id: 5,
  title: "Hardware store",
  created: "2026-11-02",
  sender: "Tool Shop",
  link: "https://paperless.example.com/documents/5",
  state: "ready",
  revision: 3,
  lines: [line(1)],
  problem: null,
  saved_at: null,
  ...over,
});

export const summary = (r: DocReceipt, over: Partial<DocSummary> = {}): DocSummary => ({
  ...r,
  matched: r.lines.filter((l) => l.item).length,
  total: r.lines.length,
  lines: undefined,
  ...over,
} as DocSummary);

export interface FakeDocs {
  choices: DocChoices;
  receipts: DocReceipt[];
  checking: boolean;
  items: ItemHit[];
  calls: { method: string; path: string; body: unknown }[];
  /** Answers for the next approve calls, in order; empty means success. */
  approveFails: { status: number; code: string; message: string }[];
  checkFails: { status: number; code: string; message: string } | null;
  listFails: boolean;
  lineFails: { status: number; code: string; message: string } | null;
}

/** An in-memory stand-in for /documents. */
export function fakeDocs(rs: DocReceipt[] = []): FakeDocs {
  const f: FakeDocs = { choices: choices(), receipts: rs, checking: false, items: [], calls: [], approveFails: [], checkFails: null, listFails: false, lineFails: null };
  const base = "/api/v1/documents";
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    f.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const find = (id: unknown) => f.receipts.find((r) => r.id === id)!;
  const err = (e: { status: number; code: string; message: string }) => HttpResponse.json({ error: { code: e.code, message: e.message } }, { status: e.status });
  server.use(
    http.get(`${base}/choices`, () => HttpResponse.json(structuredClone(f.choices))),
    http.put(`${base}/choices`, async ({ request }) => {
      await note(request, "choices");
      const body = f.calls.at(-1)!.body as { collection_id: string; tag_ids: number[]; type_ids: number[] };
      f.choices = { ...f.choices, ...body };
      return HttpResponse.json(structuredClone(f.choices));
    }),
    http.post(`${base}/check`, async ({ request }) => {
      await note(request, "check");
      if (f.checkFails) return err(f.checkFails);
      f.checking = true;
      return HttpResponse.json({ checking: true }, { status: 202 });
    }),
    http.get(base, () => {
      if (f.listFails) return err({ status: 500, code: "server_error", message: "The list is unavailable." });
      return HttpResponse.json({ receipts: f.receipts.map((r) => summary(r)), checking: f.checking, problem: null });
    }),
    http.get(`${base}/:rid`, async ({ params, request }) => {
      await note(request, "get");
      const r = f.receipts.find((x) => x.id === params.rid);
      return r ? HttpResponse.json(structuredClone(r)) : err({ status: 404, code: "not_found", message: "Not found" });
    }),
    http.get(`${base}/:rid/thumb`, () => new HttpResponse(null, { status: 404 })),
    http.get(`${base}/:rid/items`, async ({ request }) => {
      const q = new URL(request.url).searchParams.get("q") ?? "";
      await note(request, `items ${q}`);
      return HttpResponse.json(f.items.filter((i) => i.name.toLowerCase().includes(q.toLowerCase())));
    }),
    http.put(`${base}/:rid/lines/:lnid`, async ({ request, params }) => {
      await note(request, `line ${String(params.lnid)}`);
      if (f.lineFails) return err(f.lineFails);
      const body = f.calls.at(-1)!.body as { revision: number; item_id: string | null; replace: string[] };
      const r = find(params.rid);
      const l = r.lines.find((x) => x.id === params.lnid)!;
      const hit = f.items.find((i) => i.id === body.item_id);
      l.item = hit ? { id: hit.id, name: hit.name } : body.item_id ? l.item : null;
      l.proposals = l.proposals.map((p) => ({ ...p, replace: body.replace.includes(p.field) }));
      r.revision++;
      return HttpResponse.json(structuredClone(r));
    }),
    http.post(`${base}/:rid/approve`, async ({ request, params }) => {
      await note(request, "approve");
      const fail = f.approveFails.shift();
      if (fail) return err(fail);
      const r = find(params.rid);
      r.state = "saved";
      r.lines.forEach((l) => l.item && (l.state = "saved"));
      return HttpResponse.json(structuredClone(r));
    }),
    http.post(`${base}/:rid/dismiss`, async ({ request, params }) => {
      await note(request, "dismiss");
      const r = find(params.rid);
      r.state = "dismissed";
      return HttpResponse.json(structuredClone(r));
    }),
    http.post(`${base}/:rid/retry`, async ({ request, params }) => {
      await note(request, "retry");
      const r = find(params.rid);
      r.state = "saving";
      return HttpResponse.json(structuredClone(r), { status: 202 });
    }),
  );
  return f;
}
