import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Handler = (event: unknown) => void;
const ORIGIN = "https://whatsit.example.com";

/** An in-memory CacheStorage: names to url-to-text maps. */
function fakeCaches() {
  const stores = new Map<string, Map<string, string>>();
  const path = (r: RequestInfo | URL) => new URL(typeof r === "string" ? r : "url" in r ? r.url : String(r), ORIGIN).pathname;
  return {
    stores,
    async open(name: string) {
      const store = stores.get(name) ?? new Map<string, string>();
      stores.set(name, store);
      return {
        async addAll(requests: Request[]) {
          const got = await Promise.all(
            requests.map(async (r) => {
              const res = await fetch(r);
              if (!res.ok) throw new Error(`${path(r)} ${res.status}`);
              return [path(r), await res.text()] as const;
            }),
          );
          for (const [k, v] of got) store.set(k, v);
        },
        async match(r: RequestInfo | URL) {
          const v = store.get(path(r));
          return v === undefined ? undefined : new Response(v);
        },
      };
    },
    async keys() {
      return [...stores.keys()];
    },
    async delete(name: string) {
      return stores.delete(name);
    },
  };
}

let handlers: Record<string, Handler>;
let disk: ReturnType<typeof fakeCaches>;
let net: { up: boolean; broken: Set<string>; status: number; calls: string[] };

async function load(files: string[], build = files.join("|")) {
  handlers = {};
  vi.resetModules();
  vi.stubGlobal("self", {
    addEventListener: (type: string, h: Handler) => (handlers[type] = h),
    location: { origin: ORIGIN },
    clients: { claim: async () => {} },
  });
  vi.stubGlobal("__WHATSIT_FILES__", files);
  vi.stubGlobal("__WHATSIT_BUILD__", build);
  await import("./sw.ts");
}

const waited = async (type: "install" | "activate") => {
  let done: Promise<unknown> = Promise.resolve();
  handlers[type]({ waitUntil: (p: Promise<unknown>) => (done = p) });
  await done;
};

async function ask(url: string, over: Partial<Request> & { mode?: RequestMode; method?: string } = {}) {
  let answer: Promise<Response> | null = null;
  const request = { url: url.startsWith("http") ? url : ORIGIN + url, method: "GET", mode: "cors", ...over } as unknown as Request;
  handlers.fetch({ request, respondWith: (p: Promise<Response>) => (answer = p) });
  return answer as Promise<Response> | null;
}

beforeEach(() => {
  disk = fakeCaches();
  net = { up: true, broken: new Set(), status: 200, calls: [] };
  vi.stubGlobal("caches", disk);
  vi.stubGlobal("fetch", async (r: RequestInfo | URL) => {
    const path = new URL(typeof r === "string" ? r : "url" in r ? r.url : String(r), ORIGIN).pathname;
    net.calls.push(path);
    if (!net.up) throw new TypeError("offline");
    if (net.broken.has(path)) return new Response("nope", { status: 404 });
    return new Response(`${path} from the network`, { status: net.status });
  });
});
afterEach(() => vi.unstubAllGlobals());

describe("service worker", () => {
  it("never answers /api", async () => {
    await load(["/assets/app-1.js"]);
    await waited("install");
    await waited("activate");
    net.calls.length = 0;
    expect(await ask("/api/v1/auth/me")).toBeNull();
    expect(await ask("/api/v1/auth/login?next=%2Fshoot", { mode: "navigate" })).toBeNull();
    expect(await ask("/api/v1/sessions/x", { method: "PUT" })).toBeNull();
    expect(net.calls).toEqual([]); // not even looked at
  });

  it("opens /shoot offline from the stored page", async () => {
    await load(["/assets/app-1.js"]);
    await waited("install");
    await waited("activate");
    net.up = false;
    const page = await (await ask("/shoot/abc", { mode: "navigate" }))!;
    expect(await page.text()).toBe("/index.html from the network"); // stored at install
    const script = await (await ask("/assets/app-1.js"))!;
    expect(await script.text()).toBe("/assets/app-1.js from the network");
  });

  it("goes to the network first for a page, and to the stored one when the server is down", async () => {
    await load(["/assets/app-1.js"]);
    await waited("install");
    expect(await (await (await ask("/shoot", { mode: "navigate" }))!).text()).toBe("/shoot from the network");
    net.status = 502; // a proxy with nothing behind it
    expect(await (await (await ask("/shoot", { mode: "navigate" }))!).text()).toBe("/index.html from the network");
  });

  it("falls back to the stored page when the network is too slow", async () => {
    vi.useFakeTimers();
    try {
      await load(["/assets/app-1.js"]);
      await waited("install");
      vi.stubGlobal("fetch", () => new Promise(() => {}));
      const answer = ask("/shoot", { mode: "navigate" });
      await vi.advanceTimersByTimeAsync(3001);
      expect(await (await (await answer)!).text()).toBe("/index.html from the network");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the previous version until the new one is complete", async () => {
    await load(["/assets/app-1.js"]);
    await waited("install");
    await waited("activate");
    const first = [...disk.stores.keys()];
    expect(first).toHaveLength(1);

    const old = handlers; // the first version keeps running while the second one installs
    await load(["/assets/app-2.js", "/assets/app-2.css"]);
    const next = handlers;
    net.broken.add("/assets/app-2.css"); // one file of the new version fails
    await expect(waited("install")).rejects.toThrow();
    expect([...disk.stores.keys()]).toEqual(first); // half a version is never kept
    net.up = false;
    handlers = old;
    const script = await (await ask("/assets/app-1.js"))!;
    expect(await script.text()).toBe("/assets/app-1.js from the network"); // the old version still answers

    net.up = true;
    handlers = next;
    net.broken.clear();
    await waited("install");
    expect(disk.stores.size).toBe(2); // both until the new one takes over
    await waited("activate");
    expect([...disk.stores.keys()]).not.toContain(first[0]); // old stores go on activate
    expect(disk.stores.size).toBe(1);
  });

  it("a build with the same files but other contents gets its own store, and a failed install leaves the live one", async () => {
    await load(["/assets/app-1.js"], "one");
    await waited("install");
    await waited("activate");
    const live = [...disk.stores.keys()];
    await load(["/assets/app-1.js"], "two");
    net.broken.add("/index.html");
    await expect(waited("install")).rejects.toThrow();
    expect([...disk.stores.keys()]).toEqual(live);
    expect(live[0]).toBe("whatsit-one");
  });

  it("leaves other requests to the browser", async () => {
    await load(["/assets/app-1.js"]);
    expect(await ask("/shoot", { method: "POST", mode: "navigate" })).toBeNull();
    expect(await ask("https://elsewhere.example.com/x")).toBeNull();
  });
});
