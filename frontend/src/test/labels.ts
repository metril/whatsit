import { http, HttpResponse } from "msw";
import type { Label, LabelsOut, Print, Tape } from "../api/types.ts";
import { server } from "./server.ts";

export function label(n: number, over: Partial<Label> = {}): Label {
  return {
    id: `l${n}`,
    draft_id: `d${n}`,
    name: `Item ${n}`,
    photo_id: null,
    photo_purged: false,
    crop: null,
    state: "ready",
    stale: false,
    kind: "id_tag",
    lines: [`000-00${n}`, `Item ${n}`],
    show_qr: true,
    warnings: [],
    problem: null,
    picked: true,
    revision: 1,
    printed: null,
    ...over,
  };
}

export function print(over: Partial<Print> = {}): Print {
  return { id: "pr1", by: "Ada", state: "printing", label_ids: [], printed_ids: [], problem: null, created_at: "2026-12-12T10:00:00Z", ...over };
}

/** A stand-in for the label routes. */
export function fakeLabels(labels: Label[] = [], init: Partial<LabelsOut> = {}) {
  const s = {
    out: { labels, tape: { width_mm: 12, family: "tze" } as Tape, prints: [] as Print[], ready: true, ...init } as LabelsOut,
    calls: [] as { method: string; path: string; body?: unknown }[],
    /** The next print calls answer 503 this many times. */
    printFails: 0,
    tapes: [{ width_mm: 12, family: "tze" }, { width_mm: 24, family: "tze" }] as Tape[],
    /** What a print status read answers with, when it should differ from the list. */
    status: null as Print | null,
    /** The next list reads answer 503 this many times. */
    readFails: 0,
    makeError: null as null | { status: number; code: string; message: string },
  };
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    s.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const find = (id: unknown) => s.out.labels.find((l) => l.id === id)!;
  const base = "/api/v1";
  server.use(
    http.get(`${base}/sessions/:sid/labels`, async ({ request }) => {
      await note(request, "list");
      if (s.readFails > 0) {
        s.readFails--;
        return HttpResponse.json({ error: { code: "server_error", message: "no" } }, { status: 503 });
      }
      return HttpResponse.json(structuredClone(s.out));
    }),
    http.post(`${base}/sessions/:sid/labels`, async ({ request }) => {
      await note(request, "make");
      if (s.makeError) return HttpResponse.json({ error: s.makeError }, { status: s.makeError.status });
      return HttpResponse.json(structuredClone(s.out), { status: 202 });
    }),
    http.post(`${base}/labels/:id/adjust`, async ({ request, params }) => {
      await note(request, `adjust ${String(params.id)}`);
      const l = find(params.id);
      Object.assign(l, { state: "designing", revision: l.revision + 1 });
      return HttpResponse.json({ ...l }, { status: 202 });
    }),
    http.post(`${base}/labels/:id/retry`, async ({ request, params }) => {
      await note(request, `retry ${String(params.id)}`);
      const l = find(params.id);
      Object.assign(l, { state: "designing", problem: null, revision: l.revision + 1 });
      return HttpResponse.json({ ...l }, { status: 202 });
    }),
    http.put(`${base}/labels/:id/pick`, async ({ request, params }) => {
      await note(request, `pick ${String(params.id)}`);
      const l = find(params.id);
      const { on } = (await request.clone().json()) as { on: boolean };
      Object.assign(l, { picked: on, revision: l.revision + 1, state: on && l.state === "waiting" ? "designing" : l.state });
      return HttpResponse.json({ ...l });
    }),
    http.post(`${base}/sessions/:sid/prints`, async ({ request }) => {
      await note(request, "print");
      if (s.printFails > 0) {
        s.printFails--;
        return HttpResponse.json({ error: { code: "labelmaker_unreachable", message: "Can't reach the label maker. Try again." } }, { status: 503 });
      }
      const made = print({ label_ids: s.out.labels.filter((l) => l.picked).map((l) => l.id) });
      s.out.prints.push(made);
      return HttpResponse.json(made, { status: 202 });
    }),
    http.get(`${base}/prints/:id`, async ({ request }) => {
      await note(request, "status");
      return HttpResponse.json(s.status ?? s.out.prints.at(-1));
    }),
    http.get(`${base}/labelmaker/tapes`, () => HttpResponse.json(s.tapes)),
  );
  return s;
}
