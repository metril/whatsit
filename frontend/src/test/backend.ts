import { http, HttpResponse } from "msw";
import type { AiStatus, Collection, Connections, Me, Place, PlaceIn, PriceIn, PriceList, Settings, SettingsIn, TestResult, Usage, User } from "../api/types.ts";
import { server } from "./server.ts";

export const admin: User = { id: 1, name: "Ada Admin", email: "ada@example.com", is_admin: true };
export const member: User = { id: 2, name: "Sam Member", email: null, is_admin: false };

export function emptySettings(): Settings {
  const no = { set: false };
  return {
    public_url: null,
    oidc: { issuer: null, client_id: null, client_secret: no, admin_group: null, active: false },
    homebox_url: null,
    paperless_url: null,
    labelmaker_url: null,
    labelmaker_key: no,
    label_tape: { width_mm: 12, family: "tze" },
    photo_keep_days: 30,
    photos_note: null,
    ai: {
      provider: null,
      model: null,
      monthly_limit_usd: null,
      ai_send_tags: true,
      ai_mode: "continuous",
      barcode_lookup: true,
      anthropic_key: no,
      openai_key: no,
      gemini_key: no,
      ollama_url: null,
      compat_url: null,
      compat_key: no,
      },
    field_rules: { fields: {}, custom: [] },
  };
}

export function configuredSettings(): Settings {
  const s = emptySettings();
  s.public_url = "https://whatsit.example.com";
  s.oidc = { issuer: "https://id.example.com", client_id: "whatsit", client_secret: { set: true }, admin_group: "admins", active: true };
  s.homebox_url = "https://homebox.example.com";
  s.paperless_url = "https://paperless.example.com";
  s.ai.provider = "anthropic";
  s.ai.anthropic_key = { set: true };
  return s;
}

export const SENDS = [
  "Your photos, made smaller, with no camera or place details.",
  "The names of your Homebox tags, if you leave that switched on in Settings.",
  "The instructions for reading them, with any changes an admin has made to them in Settings, and the admin's field rules.",
  "When you use Chat: your question and the last few messages; the collection's name; your place names, and your tag names if you leave that switched on; and the name, maker, model, quantity, tags, place and the start of the description and notes of each item it looks up.",
  "Nothing else: no names of people in Whatsit, Homebox ids or Homebox keys.",
];

export interface Call {
  method: string;
  path: string;
  body: unknown;
}

export interface Backend {
  me: Me;
  settings: Settings;
  connections: Connections;
  setupCode: string;
  connectResult: TestResult;
  testResult: TestResult;
  saveError: { status: number; code: string; message: string } | null;
  connectionsStatus: number;
  /** Status the logout route answers with; 204 signs out. */
  logoutStatus: number;
  /** When set, AI and label maker tests fail with this status. */
  testStatus: number;
  /** When set, the OIDC test answers with this error. */
  oidcError: { status: number; code: string; message: string } | null;
  /** What /auth/me says once signed out (setup mode before OIDC is active). */
  afterLogout: Me;
  calls: Call[];
  /** Makes the matching route wait until the returned function is called. */
  hold(key: string): () => void;
  count(method: string, path: string): Call[];
  collections: Collection[];
  stale: boolean;
  prices: PriceList;
  usage: Usage;
  /** Places by collection id. */
  places: Record<string, Place[]>;
  /** When set, creating a place answers with this error. */
  placeError: { status: number; code: string; message: string } | null;
  /** What /ai/status says. */
  aiStatus: AiStatus;
}

const secretKeys: Record<string, (s: Settings) => { set: boolean }> = {
  labelmaker_key: (s) => s.labelmaker_key,
  anthropic_key: (s) => s.ai.anthropic_key,
  openai_key: (s) => s.ai.openai_key,
  gemini_key: (s) => s.ai.gemini_key,
  compat_key: (s) => s.ai.compat_key,
};

function apply(s: Settings, changes: SettingsIn) {
  for (const [key, raw] of Object.entries(changes)) {
    // The real backend drops a trailing slash from addresses.
    const value = key.endsWith("_url") && typeof raw === "string" ? raw.replace(/\/+$/, "") : raw;
    if (key in secretKeys) secretKeys[key](s).set = value !== null;
    else if (key === "ai_send_tags") s.ai.ai_send_tags = value !== false;
    else if (key === "ai_mode") s.ai.ai_mode = value === "batch" ? "batch" : "continuous";
    else if (key === "barcode_lookup") s.ai.barcode_lookup = value !== false;
    else if (key.startsWith("ai_")) (s.ai as unknown as Record<string, unknown>)[key.slice(3)] = value;
    else if (["monthly_limit_usd", "ollama_url", "compat_url"].includes(key)) (s.ai as unknown as Record<string, unknown>)[key] = value;
    else (s as unknown as Record<string, unknown>)[key] = value;
  }
}

/** What the fake server's defaults are, for the models its table starts with. */
const DEFAULT_PRICES: Record<string, [number, number]> = { "claude-opus-5-5": [4, 20], "claude-haiku-4-5": [1, 5], "gpt-6-luna": [0.1, 0.5], "gemini-4-neon": [3, 15] };
const resetTo = (body: PriceIn) => {
  const [input_usd, output_usd] = DEFAULT_PRICES[body.model] ?? [0, 0];
  return { input_usd, output_usd };
};

/** A small in-memory stand-in for the API, recording every call. */
export function fakeBackend(init: Partial<Pick<Backend, "me" | "settings" | "connections">> = {}): Backend {
  const calls: Call[] = [];
  // Each hold() delays the next matching call; calls after the held ones go straight through.
  const gates = new Map<string, Promise<void>[]>();
  const wait = (key: string) => gates.get(key)?.shift();
  const b: Backend = {
    me: init.me ?? { state: "signed_in", user: admin },
    settings: init.settings ?? configuredSettings(),
    connections: init.connections ?? {
      homebox: { server_configured: true, connected: false, account: null, needs_reconnect: false },
      paperless: { server_configured: true, connected: false, account: null, needs_reconnect: false },
    },
    setupCode: "123456",
    connectResult: { ok: true, message: "Connected as ada" },
    testResult: { ok: true, message: "Works." },
    saveError: null,
    connectionsStatus: 200,
    logoutStatus: 204,
    testStatus: 200,
    oidcError: null,
    afterLogout: { state: "signed_out", user: null },
    calls,
    hold(key) {
      let release = () => {};
      gates.set(key, [...(gates.get(key) ?? []), new Promise<void>((resolve) => (release = resolve))]);
      return release;
    },
    count: (method, path) => calls.filter((c) => c.method === method && c.path === path),
    collections: [{ id: "c0000000-0000-4000-8000-000000000001", name: "Home" }],
    stale: false,
    prices: {
      checked: "2026-12-12",
      prices: [
        { provider: "anthropic", model: "claude-opus-5-5", input_usd: 4, output_usd: 20, edited: false },
        { provider: "anthropic", model: "claude-haiku-4-5", input_usd: 1, output_usd: 5, edited: false },
        { provider: "openai", model: "gpt-6-luna", input_usd: 0.1, output_usd: 0.5, edited: false },
        { provider: "gemini", model: "gemini-4-neon", input_usd: 3, output_usd: 15, edited: false },
      ],
    },
    usage: { month: "2026-12", limit_usd: null, spent_usd: 0, reserved_usd: 0, unpriced_calls: 0, people: [] },
    places: {},
    placeError: null,
    aiStatus: { on: true, provider: "anthropic", sends: SENDS, paused: null },
  };
  const rec = async (request: Request, path: string) => {
    const text = await request.clone().text();
    calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const base = "/api/v1";
  server.use(
    http.get(`${base}/health`, () => HttpResponse.json({ status: "ok", version: "1.2.3" })),
    http.get(`${base}/auth/me`, () => HttpResponse.json(b.me)),
    http.post(`${base}/auth/setup`, async ({ request }) => {
      await rec(request, "/auth/setup");
      const { code } = (await request.json()) as { code: string };
      if (code !== b.setupCode)
        return HttpResponse.json({ error: { code: "invalid_setup_code", message: "That setup code is not correct" } }, { status: 401 });
      b.me = { state: "signed_in", user: admin };
      return HttpResponse.json(b.me);
    }),
    http.post(`${base}/auth/logout`, async ({ request }) => {
      await rec(request, "/auth/logout");
      if (b.logoutStatus !== 204)
        return HttpResponse.json({ error: { code: "server_error", message: "Sign-out failed on the server." } }, { status: b.logoutStatus });
      b.me = b.afterLogout;
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${base}/auth/oidc-test`, async ({ request }) => {
      await rec(request, "/auth/oidc-test");
      const gate = wait("POST /auth/oidc-test");
      await gate;
      if (b.oidcError) return HttpResponse.json({ error: b.oidcError }, { status: b.oidcError.status });
      return HttpResponse.json({ authorize_url: "https://id.example.com/authorize?x=1" });
    }),
    http.get(`${base}/settings`, async () => {
      const snapshot = structuredClone(b.settings); // what the server knew when the request arrived
      await wait("GET /settings");
      return HttpResponse.json(snapshot);
    }),
    http.put(`${base}/settings`, async ({ request }) => {
      await rec(request, "/settings");
      await wait("PUT /settings");
      if (b.saveError) return HttpResponse.json({ error: b.saveError }, { status: b.saveError.status });
      apply(b.settings, calls.at(-1)!.body as SettingsIn);
      return HttpResponse.json(b.settings);
    }),
    http.get(`${base}/documents`, () => HttpResponse.json({ receipts: [], checking: false, problem: null })),
    http.get(`${base}/collections/:cid/tidies`, () => HttpResponse.json([])),
    http.get(`${base}/ai/status`, () => HttpResponse.json(structuredClone(b.aiStatus))),
    http.get(`${base}/settings/prices`, () => HttpResponse.json(structuredClone(b.prices))),
    http.put(`${base}/settings/prices`, async ({ request }) => {
      await rec(request, "/settings/prices");
      const body = calls.at(-1)!.body as PriceIn;
      const at = b.prices.prices.findIndex((p) => p.provider === body.provider && p.model === body.model);
      const reset = body.input_usd === null;
      if (reset && at >= 0 && b.prices.prices[at].edited) b.prices.prices[at] = { ...b.prices.prices[at], ...resetTo(body), edited: false };
      else if (!reset) {
        const row = { provider: body.provider, model: body.model, input_usd: body.input_usd!, output_usd: body.output_usd!, edited: true };
        if (at >= 0) b.prices.prices[at] = row;
        else b.prices.prices.push(row);
      }
      return HttpResponse.json(structuredClone(b.prices));
    }),
    http.get(`${base}/custom-fields`, () => HttpResponse.json(b.settings.field_rules.custom.map((c) => ({ name: c.name, type: "text" })))),
    http.get(`${base}/settings/prompts`, () => HttpResponse.json([])), // fakePrompts() replaces this
    http.get(`${base}/settings/usage`, () => HttpResponse.json(structuredClone(b.usage))),
    http.post(`${base}/settings/test/:service`, async ({ request, params }) => {
      await rec(request, `/settings/test/${String(params.service)}`);
      await wait(`POST /settings/test/${String(params.service)}`);
      if (b.testStatus !== 200) return HttpResponse.json({ error: { code: "server_error", message: "The test could not run." } }, { status: b.testStatus });
      return HttpResponse.json(b.testResult);
    }),
    http.get(`${base}/me/connections`, () => {
      if (b.connectionsStatus === 401) {
        b.me = { state: "signed_out", user: null }; // an expired session
        return HttpResponse.json({ error: { code: "auth_required", message: "Sign in required" } }, { status: 401 });
      }
      if (b.connectionsStatus !== 200) return HttpResponse.json({ error: { code: "server_error", message: "Connections are unavailable." } }, { status: b.connectionsStatus });
      return HttpResponse.json(b.connections);
    }),
    http.get(`${base}/collections`, async () => {
      await wait("GET /collections");
      return HttpResponse.json({ collections: b.collections, stale: b.stale });
    }),
    http.get(`${base}/collections/:cid/places`, async ({ params }) => {
      const cid = String(params.cid);
      calls.push({ method: "GET", path: `/collections/${cid}/places`, body: undefined });
      await wait("GET /places");
      if (!b.collections.some((c) => c.id === cid))
        return HttpResponse.json({ error: { code: "not_found", message: "Not found" } }, { status: 404 });
      return HttpResponse.json(structuredClone(b.places[cid] ?? []));
    }),
    http.post(`${base}/collections/:cid/places`, async ({ request, params }) => {
      const cid = String(params.cid);
      await rec(request, `/collections/${cid}/places`);
      await wait("POST /places");
      if (b.placeError) return HttpResponse.json({ error: b.placeError }, { status: b.placeError.status });
      const body = calls.at(-1)!.body as PlaceIn;
      const made: Place = { id: `p${(b.places[cid]?.length ?? 0) + 100}-0000-4000-8000-000000000000`, name: body.name, children: [] };
      const tree = (b.places[cid] ??= []);
      const find = (level: Place[]): Place | undefined => {
        for (const p of level) {
          if (p.id === body.parent_id) return p;
          const hit = find(p.children);
          if (hit) return hit;
        }
      };
      (body.parent_id ? (find(tree)?.children ?? tree) : tree).push(made);
      return HttpResponse.json(made, { status: 201 });
    }),
    http.put(`${base}/me/connections/:service`, async ({ request, params }) => {
      const service = params.service as "homebox" | "paperless";
      await rec(request, `/me/connections/${service}`);
      await wait(`PUT /me/connections/${service}`);
      if (b.connectResult.ok) b.connections[service] = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
      return HttpResponse.json(b.connectResult);
    }),
    http.delete(`${base}/me/connections/:service`, async ({ request, params }) => {
      const service = params.service as "homebox" | "paperless";
      await rec(request, `/me/connections/${service}`);
      await wait(`DELETE /me/connections/${service}`);
      b.connections[service] = { server_configured: true, connected: false, account: null, needs_reconnect: false };
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return b;
}
