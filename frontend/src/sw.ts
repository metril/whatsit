// The service worker: keeps the built files and the page on the phone, so /shoot opens with no signal.
// It never answers /api, and it never reloads a page that is open. The build puts the file list in front of it.
declare const __WHATSIT_FILES__: string[];

interface Scope {
  addEventListener(type: string, handler: (event: never) => void): void;
  location: { origin: string };
  clients: { claim(): Promise<void> };
}
interface Wait {
  waitUntil(p: Promise<unknown>): void;
}
interface Ask extends Wait {
  request: Request;
  respondWith(p: Promise<Response>): void;
}

const sw = self as unknown as Scope;
const PAGE = "/index.html";
const PREFIX = "whatsit-";
const WAIT_MS = 3000;

// The name changes with the file list (the built files carry a hash in their names), so a new build gets its own store.
const files = [PAGE, ...__WHATSIT_FILES__.filter((f) => f !== PAGE)];
const STORE = PREFIX + [...files.join("|")].reduce((h, c) => (Math.imul(h, 31) + c.charCodeAt(0)) >>> 0, 7).toString(36);

sw.addEventListener("install", (event: Wait) => {
  // The new store is built beside the old one. If any file fails, it is thrown away and the old version stays in charge.
  event.waitUntil(
    (async () => {
      const store = await caches.open(STORE);
      try {
        await store.addAll(files.map((f) => new Request(new URL(f, sw.location.origin), { cache: "reload" })));
      } catch (e) {
        await caches.delete(STORE);
        throw e;
      }
    })(),
  );
});

sw.addEventListener("activate", (event: Wait) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) if (name.startsWith(PREFIX) && name !== STORE) await caches.delete(name);
      await sw.clients.claim(); // takes over pages without reloading them
    })(),
  );
});

async function page(request: Request): Promise<Response> {
  const stored = async () => (await caches.open(STORE)).match(PAGE);
  try {
    const answer = await Promise.race([
      fetch(request),
      new Promise<never>((_, no) => setTimeout(() => no(new Error("slow")), WAIT_MS)),
    ]);
    if (answer.status < 500) return answer; // a server that is down or a proxy with nothing behind it is as good as no signal
  } catch {
    /* no signal, or too slow */
  }
  return (await stored()) ?? fetch(request);
}

sw.addEventListener("fetch", (event: Ask) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== sw.location.origin || url.pathname.startsWith("/api/")) return; // not ours
  if (request.mode === "navigate") return event.respondWith(page(request));
  event.respondWith(
    (async () => (await (await caches.open(STORE)).match(request)) ?? fetch(request))(),
  );
});
