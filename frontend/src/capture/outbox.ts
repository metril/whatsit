import { sendShot } from "./send.ts";

export interface Shot {
  id: string;
  owner: number;
  ownerName: string;
  sessionId: string;
  collectionId: string;
  groupId: string;
  placeId: string | null;
  placePath: string[];
  seq: number;
  takenAt: string;
  type: string;
  bytes: ArrayBuffer;
  /** A retake: the photo this one stands in for. The server drops the old one only once this one is stored. */
  replaces?: string;
  state: "waiting" | "refused";
  reason?: string;
}

/** The row's bytes with the current facts from `meta`. After a move or a refusal only `meta` changes, so a big photo is never rewritten. */
function whole(m: Meta, row: Shot): Shot {
  return { ...row, owner: m.owner, sessionId: m.sessionId, collectionId: m.collectionId, groupId: m.groupId, state: m.state, reason: m.reason };
}

/** A shot without its bytes: what is listed and counted, so a thousand photos never sit in memory. */
export type Meta = Omit<Shot, "bytes"> & { size: number; lease?: { by: string; until: number } };

/**
 * `phone`: written and committed. `server` is only for a caller that has the server's receipt in hand.
 * `nowhere`: not on the phone. The photo is held in memory and sent in the background; `rescued` says
 * later whether the server has it. keep never waits for that, so the shutter never does either.
 */
export type Kept =
  | { where: "phone" }
  | { where: "server" }
  | { where: "nowhere"; why: "full" | "unavailable"; rescued: Promise<boolean> };

const DB = "whatsit";
const SHOTS = "shots"; // the whole shot, bytes included
const META = "meta"; // the same shot without bytes, written in the same transaction
const OPEN_TIMEOUT_MS = 4000;

export function newId(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export function toMeta(shot: Shot): Meta {
  const { bytes, ...rest } = shot;
  return { ...rest, size: bytes.byteLength };
}

const order = (a: Meta, b: Meta) => a.seq - b.seq || (a.id < b.id ? -1 : 1);
const ask = <T>(r: IDBRequest<T>) =>
  new Promise<T>((resolve, reject) => {
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
export const isFull = (e: unknown) => e instanceof DOMException && e.name === "QuotaExceededError";
const isClosing = (e: unknown) => e instanceof DOMException && (e.name === "InvalidStateError" || e.name === "TransactionInactiveError");

interface Stores {
  shots: IDBObjectStore;
  meta: IDBObjectStore;
}

export function createOutbox(opts: { idb?: () => IDBFactory | undefined } = {}) {
  const factory = opts.idb ?? (() => (typeof indexedDB === "undefined" ? undefined : indexedDB));
  let conn: { f: IDBFactory; db: Promise<IDBDatabase> } | null = null;
  const listeners = new Set<() => void>();
  let channel: BroadcastChannel | null = null;
  let asked = false;

  function drop(db: IDBDatabase) {
    conn?.db.then((d) => {
      if (d === db) conn = null;
    }, () => {});
    try {
      db.close();
    } catch {
      /* already closed */
    }
  }

  function open(): Promise<IDBDatabase> {
    const f = factory();
    if (!f) return Promise.reject(new Error("IndexedDB is missing"));
    if (conn && conn.f === f) return conn.db;
    if (conn) void conn.db.then((d) => d.close(), () => {}); // another factory: the old connection is no use
    const db = new Promise<IDBDatabase>((resolve, reject) => {
      let req: IDBOpenDBRequest;
      try {
        req = f.open(DB, 1);
      } catch (e) {
        reject(e);
        return;
      }
      let late = false;
      // A version change in another tab can leave the open waiting: give up for now, not for ever.
      const timer = setTimeout(() => {
        late = true;
        reject(new Error("IndexedDB is blocked"));
      }, OPEN_TIMEOUT_MS);
      req.onupgradeneeded = () => {
        for (const name of [SHOTS, META]) if (!req.result.objectStoreNames.contains(name)) req.result.createObjectStore(name, { keyPath: "id" });
      };
      req.onsuccess = () => {
        clearTimeout(timer);
        const d = req.result;
        if (late) return d.close();
        d.onversionchange = () => drop(d); // another tab wants to upgrade: let go
        d.onclose = () => drop(d); // the browser closed it by itself
        resolve(d);
      };
      req.onerror = () => {
        clearTimeout(timer);
        reject(req.error);
      };
    });
    const mine = { f, db };
    conn = mine;
    db.catch(() => {
      if (conn === mine) conn = null;
    });
    return db;
  }

  /** Resolves on the transaction's `complete`, never on a request's success: that only means "queued". */
  async function run<T>(mode: IDBTransactionMode, body: (s: Stores) => Promise<T>): Promise<T> {
    for (let attempt = 0; ; attempt++) {
      const db = await open();
      let t: IDBTransaction;
      try {
        t = db.transaction([SHOTS, META], mode, mode === "readwrite" ? { durability: "strict" } : undefined);
      } catch (e) {
        if (attempt === 0 && isClosing(e)) {
          drop(db);
          continue;
        }
        throw e;
      }
      const finished = new Promise<void>((resolve, reject) => {
        t.oncomplete = () => resolve();
        t.onabort = () => reject(t.error ?? new DOMException("The transaction was aborted.", "AbortError"));
      });
      finished.catch(() => {});
      let value: T;
      try {
        value = await body({ shots: t.objectStore(SHOTS), meta: t.objectStore(META) });
      } catch (e) {
        try {
          t.abort();
        } catch {
          /* already finished */
        }
        throw e;
      }
      await finished;
      return value;
    }
  }

  function announce() {
    for (const l of listeners) l();
    if (channel) channel.postMessage("changed");
    else if (typeof BroadcastChannel !== "undefined") {
      const once = new BroadcastChannel("whatsit-outbox"); // nobody here is listening, but other tabs may be
      once.postMessage("changed");
      once.close();
    }
  }

  function persist() {
    if (asked) return;
    asked = true;
    // Asks the browser not to clear the photos when space runs low. Never waited for.
    void (async () => {
      try {
        await navigator.storage?.persist?.();
      } catch {
        /* not supported here */
      }
    })();
  }

  const self = {
    /** Resolves at once. `phone`: written and committed. `nowhere`: not on the phone; it is being sent from memory, and `rescued` says later whether the server has it. */
    async keep(shot: Shot): Promise<Kept> {
      persist();
      try {
        await run("readwrite", async ({ shots, meta }) => {
          await Promise.all([ask(shots.put(shot)), ask(meta.put(toMeta(shot)))]);
        });
        announce();
        return { where: "phone" };
      } catch (e) {
        const why = isFull(e) ? "full" : "unavailable";
        const rescued = sendShot(shot, { direct: true }).then((o) => o.ok, () => false);
        return { where: "nowhere", why, rescued };
      }
    },

    /** Everything on the phone, without bytes. Small even for thousands of photos. */
    async meta(): Promise<Meta[]> {
      return (await run("readonly", ({ meta }) => ask(meta.getAll() as IDBRequest<Meta[]>))).sort(order);
    },

    /** One person's shots, oldest first, bytes included: for tests and small sets. The uploader never calls this. */
    async list(owner: number): Promise<Shot[]> {
      return run("readonly", async ({ shots, meta }) => {
        const mine = ((await ask(meta.getAll() as IDBRequest<Meta[]>)) ?? []).filter((m) => m.owner === owner).sort(order);
        return Promise.all(mine.map(async (m) => whole(m, await ask(shots.get(m.id) as IDBRequest<Shot>))));
      });
    },

    /** One shot with its bytes. */
    async take(id: string): Promise<Shot | undefined> {
      return run("readonly", async ({ shots, meta }) => {
        const [row, m] = await Promise.all([ask(shots.get(id) as IDBRequest<Shot | undefined>), ask(meta.get(id) as IDBRequest<Meta | undefined>)]);
        return row && m ? whole(m, row) : undefined;
      });
    },

    /** Another collection for photos that had no access. Their groups get new ids too: a group belongs to one session. */
    async move(shotIds: string[], sessionId: string, collectionId: string): Promise<void> {
      await run("readwrite", async ({ meta }) => {
        const groups = new Map<string, string>();
        for (const id of shotIds) {
          const m = await ask(meta.get(id) as IDBRequest<Meta | undefined>);
          if (!m) continue;
          if (!groups.has(m.groupId)) groups.set(m.groupId, newId());
          const next: Meta = { ...m, sessionId, collectionId, groupId: groups.get(m.groupId)!, state: "waiting", lease: undefined };
          delete next.reason;
          await ask(meta.put(next)); // only the small row: the photo's bytes stay as they are
        }
      });
      announce();
    },

    /** Marks shots the server will not take. They stay until the person decides. */
    async refuse(ids: string[], reason: string): Promise<void> {
      await run("readwrite", async ({ meta }) => {
        for (const id of ids) {
          const m = await ask(meta.get(id) as IDBRequest<Meta | undefined>);
          if (m) await ask(meta.put({ ...m, state: "refused", reason, lease: undefined }));
        }
      });
      announce();
    },

    /** The person asked to try these again. */
    async retry(ids: string[]): Promise<void> {
      await run("readwrite", async ({ meta }) => {
        for (const id of ids) {
          const m = await ask(meta.get(id) as IDBRequest<Meta | undefined>);
          if (!m || m.state !== "refused") continue;
          const next: Meta = { ...m, state: "waiting", lease: undefined };
          delete next.reason;
          await ask(meta.put(next));
        }
      });
      announce();
    },

    /** The person confirmed: this photo is not wanted. */
    async remove(id: string): Promise<void> {
      await run("readwrite", async ({ shots, meta }) => {
        await Promise.all([ask(shots.delete(id)), ask(meta.delete(id))]);
      });
      announce();
    },

    /**
     * Delete a row after the server's receipt matched. Only if the row is still the one that was sent:
     * a photo moved to another collection meanwhile stays, and goes again.
     */
    async confirm(sent: Pick<Shot, "id" | "owner" | "sessionId" | "collectionId" | "groupId">): Promise<boolean> {
      const gone = await run("readwrite", async ({ shots, meta }) => {
        const m = await ask(meta.get(sent.id) as IDBRequest<Meta | undefined>);
        if (!m || m.owner !== sent.owner || m.sessionId !== sent.sessionId || m.collectionId !== sent.collectionId || m.groupId !== sent.groupId) return false;
        await Promise.all([ask(shots.delete(sent.id)), ask(meta.delete(sent.id))]);
        return true;
      });
      announce();
      return gone;
    },

    /** Take a short lease on a photo so two tabs do not both send it. A crashed tab's lease runs out. Exactly one caller wins. */
    async claim(id: string, by: string, ms: number, now = Date.now()): Promise<boolean> {
      return run("readwrite", async ({ meta }) => {
        const m = await ask(meta.get(id) as IDBRequest<Meta | undefined>);
        if (!m || m.state !== "waiting") return false;
        // A lease further away than any lease lasts came from a clock that was wrong: it holds nothing.
        if (m.lease && m.lease.until > now && m.lease.until <= now + ms && m.lease.by !== by) return false;
        await ask(meta.put({ ...m, lease: { by, until: now + ms } }));
        return true;
      });
    },

    async release(by: string, id?: string): Promise<void> {
      await run("readwrite", async ({ meta }) => {
        const all = id ? [await ask(meta.get(id) as IDBRequest<Meta | undefined>)] : await ask(meta.getAll() as IDBRequest<Meta[]>);
        for (const m of all) if (m?.lease?.by === by) await ask(meta.put({ ...m, lease: undefined }));
      });
    },

    /** Called after anything changes, here or in another tab. */
    subscribe(listener: () => void): () => void {
      if (listeners.size === 0 && typeof BroadcastChannel !== "undefined") {
        channel = new BroadcastChannel("whatsit-outbox");
        channel.onmessage = () => {
          for (const l of listeners) l();
        };
      }
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) {
          channel?.close();
          channel = null;
        }
      };
    },

    /** Let go of the database, for a test or a page going away. */
    close() {
      const c = conn;
      conn = null;
      void c?.db.then((d) => d.close(), () => {});
    },
  };
  return self;
}

export type Outbox = ReturnType<typeof createOutbox>;
export const outbox = createOutbox();
