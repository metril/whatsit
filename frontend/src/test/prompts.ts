import { http, HttpResponse } from "msw";
import type { PromptName, PromptVersion, PromptView, TryIn, TryOut, TryKind } from "../api/types.ts";
import { server } from "./server.ts";

const TITLES: [PromptName, string, TryKind][] = [
  ["recognise", "Read a photo", "photo_collection"],
  ["correct", "Correct a reading", "photo_words"],
  ["label", "Design a label", "item"],
  ["match", "Match a document", "document"],
  ["find_look", "Find: look at the photo", "photo"],
  ["find_rank", "Find: pick the items", "photo_collection"],
  ["tidy", "Tidy an item", "item"],
  ["chat", "Ask about items", "question"],
];

export interface PromptCall {
  method: string;
  path: string;
  body: unknown;
}

/** An in-memory stand-in for the prompt routes, recording every call. */
export function fakePrompts() {
  const calls: PromptCall[] = [];
  const views: PromptView[] = TITLES.map(([name, title, try_input]) => ({
    name,
    title,
    text: `Default ${name} words.`,
    default_text: `Default ${name} words.`,
    fixed: `Fixed rules for ${name}.`,
    edited: false,
    version: 1,
    default_improved: false,
    try_input,
  }));
  const history: Partial<Record<PromptName, PromptVersion[]>> = {};
  const s = {
    calls,
    views,
    history,
    /** Answers the next write with a conflict. */
    conflict: false,
    tryStatus: 200,
    tryOut: {
      current: { rows: [{ label: "Name", value: "Hammer" }, { label: "Notes", value: "Old" }], error: null },
      draft: { rows: [{ label: "Name", value: "Hammer" }, { label: "Notes", value: "New" }], error: null },
    } as TryOut,
    hold: null as Promise<void> | null,
    of: (name: PromptName) => views.find((v) => v.name === name)!,
    paths: (method: string) => calls.filter((c) => c.method === method).map((c) => c.path),
  };
  const err = (status: number, code: string, message: string) => HttpResponse.json({ error: { code, message } }, { status });
  const base = "/api/v1/settings/prompts";
  const write = async (request: Request, name: PromptName, what: string, change: (v: PromptView, body: Record<string, unknown>) => PromptVersion["note"]) => {
    const body = (await request.json()) as Record<string, unknown>;
    calls.push({ method: request.method, path: what === "restore" ? `restore ${name} ${new URL(request.url).pathname.split("/").pop()}` : `${what} ${name}`, body });
    if (s.conflict) {
      s.conflict = false;
      return err(409, "prompt_changed", "Someone changed this prompt. Reload it and try again.");
    }
    const v = s.of(name);
    const note = change(v, body);
    v.version += 1;
    (history[name] ??= []).unshift({ id: v.version * 10, text: v.text, note, saved_by: "Ada Admin", saved_at: "2026-12-13T09:30:00Z" });
    return HttpResponse.json(structuredClone(v));
  };
  const items = [{ id: "i1", name: "Claw hammer", place: "Shed", url: null }];
  server.use(
    http.get(`${base}/items`, ({ request }) => {
      const url = new URL(request.url);
      calls.push({ method: "GET", path: `items ${url.searchParams.get("collection_id")} ${url.searchParams.get("q")}`, body: undefined });
      return HttpResponse.json(items);
    }),
    http.get(base, () => HttpResponse.json(structuredClone(views))),
    http.get(`${base}/:name/history`, ({ params }) => HttpResponse.json(history[params.name as PromptName] ?? [])),
    http.put(`${base}/:name`, ({ request, params }) =>
      write(request, params.name as PromptName, "save", (v, b) => {
        v.text = String(b.text);
        v.edited = true;
        return "edited";
      }),
    ),
    http.post(`${base}/:name/reset`, ({ request, params }) =>
      write(request, params.name as PromptName, "reset", (v) => {
        Object.assign(v, { text: v.default_text, edited: false, default_improved: false });
        return "reset";
      }),
    ),
    http.post(`${base}/:name/keep`, ({ request, params }) =>
      write(request, params.name as PromptName, "keep", (v) => {
        v.default_improved = false;
        return "kept";
      }),
    ),
    http.post(`${base}/:name/restore/:vid`, ({ request, params }) =>
      write(request, params.name as PromptName, "restore", (v) => {
        const old = (history[params.name as PromptName] ?? []).find((h) => h.id === Number(params.vid));
        v.text = old?.text ?? v.text;
        v.edited = true;
        return "restored";
      }),
    ),
    http.post(`${base}/:name/try`, async ({ request, params }) => {
      const body = (await request.json()) as TryIn;
      calls.push({ method: "POST", path: `try ${String(params.name)}`, body });
      await s.hold;
      if (s.tryStatus === 409) return err(409, "ai_paused", "AI is paused until the monthly limit resets.");
      if (s.tryStatus !== 200) return err(s.tryStatus, "ai_failed", "AI couldn't be reached. Try again.");
      return HttpResponse.json(s.tryOut);
    }),
  );
  return s;
}
