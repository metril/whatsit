import { randomUUID } from "node:crypto";
import { json, listen, readBody } from "./listen.ts";
import type { Stub } from "./listen.ts";

export const HOMEBOX_TOKEN = "homebox-key-for-tests";
export const HOMEBOX_ACCOUNT = "Hana Homebox";
/** A second person with a collection of her own. */
export const HOMEBOX_TOKEN_B = "homebox-key-b-for-tests";
export const HOMEBOX_ACCOUNT_B = "Ben Homebox";
export const COLLECTION_HOME = "c0000000-0000-4000-8000-0000000000a1";
export const COLLECTION_SHED = "c0000000-0000-4000-8000-0000000000a2";

const PEOPLE: Record<string, { name: string; collection: { id: string; name: string } }> = {
  [HOMEBOX_TOKEN]: { name: HOMEBOX_ACCOUNT, collection: { id: COLLECTION_HOME, name: "Home" } },
  [HOMEBOX_TOKEN_B]: { name: HOMEBOX_ACCOUNT_B, collection: { id: COLLECTION_SHED, name: "Shed" } },
};
/** Tags of the collection; the AI is sent their names and never their ids. */
export const TAG_NAME = "Fasteners";
export const TAG_ID = "7a600000-0000-4000-8000-0000000000f1";
const TAGS = [{ id: TAG_ID, name: TAG_NAME }];
const LOCATION_TYPE = "11f49f50-6f77-456a-9688-b90c476d2d33";
const ITEM_TYPE = "11f49f50-6f77-456a-9688-b90c476d2d34";

export interface Seen {
  method: string;
  path: string;
  tenant: string | null;
  /** A POST to /entities: a new place (a location type) or a new item. */
  kind?: "place" | "item";
}

/** An item as Homebox keeps it, with the pictures sent to it. */
export interface StubItem {
  id: string;
  name: string;
  description: string;
  quantity: number;
  parentId: string;
  manufacturer: string;
  modelNumber: string;
  serialNumber: string;
  notes: string;
  tagIds: string[];
  attachments: { id: string; title: string; primary: boolean; bytes: number }[];
  /** How many PUTs it has had. */
  puts: number;
}

export interface HomeboxStub extends Stub {
  /** Every request, in order. */
  seen: Seen[];
  /** Every request that could change something in Homebox. */
  writes: () => Seen[];
  /** Writes that are not a new place: none may ever happen unless a test allows saving. */
  unapproved: () => Seen[];
  /** The items made so far, oldest first. */
  items: StubItem[];
  /** The id of the place that exists in the home collection. */
  garage: string;
  /** While true, every request is dropped with no answer, as if the server were off. */
  down: boolean;
  /** Pictures bigger than this many bytes are answered 413; null is no limit. */
  uploadLimit: number | null;
  /** Holds every picture upload until the returned function is called. */
  holdUploads: () => () => void;
  /** Uploads that have arrived and are waiting. */
  held: () => number;
}

interface Node {
  id: string;
  name: string;
  type: "location";
  children: Node[];
}

/**
 * Homebox as whatsit sees it: who the key belongs to, the collections it reaches, a tree of places,
 * and the writes whatsit may make: a new place, and (once an item is approved and saved) items with
 * their pictures. It remembers every request, and answers any other write with an error so that a
 * test can fail on it.
 */
export async function startHomebox(): Promise<HomeboxStub> {
  const seen: Seen[] = [];
  const trees = new Map<string, Node[]>([
    [COLLECTION_HOME, [{ id: randomUUID(), name: "Garage", type: "location", children: [] }]],
    [COLLECTION_SHED, []],
  ]);
  const items: StubItem[] = [];
  let hold: Promise<void> | null = null;
  let waiting = 0;
  const find = (level: Node[], id: string): Node | undefined => {
    for (const n of level) {
      if (n.id === id) return n;
      const hit = find(n.children, id);
      if (hit) return hit;
    }
  };
  const stub = await listen(async (req, res, url) => {
    const method = req.method ?? "GET";
    const tenant = (req.headers["x-tenant"] as string | undefined) ?? null;
    const entry: Seen = { method, path: url.pathname, tenant };
    seen.push(entry);
    if (api.down) return void req.socket.destroy();
    if (url.pathname === "/api/v1/status") return json(res, 200, { build: { version: "0.27.1" } });
    const token = /^Bearer (.+)$/.exec(req.headers.authorization ?? "")?.[1] ?? "";
    const me = PEOPLE[token];
    if (!me) return json(res, 401, {});
    if (url.pathname === "/api/v1/users/self") return json(res, 200, { item: { name: me.name, email: "person@example.com" } });
    if (url.pathname === "/api/v1/groups/all") return json(res, 200, [me.collection]);
    if (tenant !== me.collection.id) return json(res, 403, {}); // somebody else's collection
    const tree = trees.get(tenant) ?? [];
    if (url.pathname === "/api/v1/entities/tree" && method === "GET") return json(res, 200, tree);
    if (url.pathname === "/api/v1/tags" && method === "GET") return json(res, 200, TAGS);
    if (url.pathname === "/api/v1/entity-types" && method === "GET") {
      return json(res, 200, [
        { id: ITEM_TYPE, name: "Item", isLocation: false },
        { id: LOCATION_TYPE, name: "Location", isLocation: true },
      ]);
    }
    const entityId = /^\/api\/v1\/entities\/([0-9a-f-]{36})(\/attachments)?$/.exec(url.pathname);
    const known = (id: string) => find(tree, id) !== undefined || items.some((i) => i.id === id);
    if (url.pathname === "/api/v1/entities" && method === "POST") {
      const body = JSON.parse(await readBody(req)) as { name: string; parentId?: string; entityTypeId?: string } & Partial<StubItem>;
      if (body.entityTypeId === LOCATION_TYPE) {
        entry.kind = "place";
        const made: Node = { id: randomUUID(), name: body.name, type: "location", children: [] };
        (body.parentId ? (find(tree, body.parentId)?.children ?? tree) : tree).push(made);
        return json(res, 201, { id: made.id, name: made.name });
      }
      entry.kind = "item";
      if (!body.parentId || !known(body.parentId)) return json(res, 404, { error: "Not Found" });
      const made: StubItem = {
        id: randomUUID(),
        name: body.name,
        description: body.description ?? "",
        quantity: body.quantity ?? 1,
        parentId: body.parentId,
        manufacturer: body.manufacturer ?? "",
        modelNumber: body.modelNumber ?? "",
        serialNumber: "",
        notes: "",
        tagIds: body.tagIds ?? [],
        attachments: [],
        puts: 0,
      };
      items.push(made);
      return json(res, 201, shown(made));
    }
    if (url.pathname === "/api/v1/entities" && method === "GET") {
      const rows = [...items].reverse().map(shown);
      return json(res, 200, { page: 1, pageSize: 100, total: rows.length, items: rows.slice(0, 100) });
    }
    if (entityId && !entityId[2] && method === "GET") {
      const item = items.find((i) => i.id === entityId[1]);
      if (item) return json(res, 200, shown(item));
      const place = find(tree, entityId[1]);
      return place ? json(res, 200, { id: place.id, name: place.name, entityType: { isLocation: true } }) : json(res, 404, { error: "Not Found" });
    }
    if (entityId && !entityId[2] && method === "PUT") {
      const item = items.find((i) => i.id === entityId[1]);
      const body = JSON.parse(await readBody(req)) as Partial<StubItem>;
      if (!item) return json(res, 404, { error: "Not Found" });
      if (body.parentId && !known(body.parentId)) return json(res, 404, { error: "Not Found" });
      // A PUT replaces the whole item, as Homebox does: what the body leaves out goes back to its default.
      const defaults = { name: "", description: "", quantity: 1, parentId: "", manufacturer: "", modelNumber: "", serialNumber: "", notes: "", tagIds: [] as string[] };
      for (const [k, fallback] of Object.entries(defaults)) Object.assign(item, { [k]: (body as Record<string, unknown>)[k] ?? fallback });
      item.puts += 1;
      return json(res, 200, shown(item));
    }
    if (entityId?.[2] && method === "POST") {
      const item = items.find((i) => i.id === entityId[1]);
      const raw = await readBody(req, "latin1");
      if (!item) return json(res, 404, { error: "Not Found" });
      if (hold) {
        waiting += 1;
        await hold;
        waiting -= 1;
        if (req.socket.destroyed) return; // the caller has gone: this upload never arrived
      }
      if (api.uploadLimit !== null && raw.length > api.uploadLimit) return json(res, 413, { error: "too large" });
      const field = (name: string) => new RegExp(`name="${name}"\\r\\n\\r\\n([^\\r]*)`).exec(raw)?.[1] ?? "";
      item.attachments.push({ id: randomUUID(), title: field("name"), primary: field("primary") === "true", bytes: raw.length });
      return json(res, 201, shown(item));
    }
    json(res, method === "GET" ? 404 : 500, { error: "not something whatsit may do" });
  });
  const shown = (i: StubItem) => {
    const parent = [...trees.values()].map((t) => find(t, i.parentId)).find((n) => n !== undefined);
    const where = parent ? { id: parent.id, name: parent.name } : { id: i.parentId, name: "" };
    return {
      id: i.id,
      name: i.name,
      description: i.description,
      quantity: i.quantity,
      manufacturer: i.manufacturer,
      modelNumber: i.modelNumber,
      serialNumber: i.serialNumber,
      notes: i.notes,
      parent: where,
      location: where,
      entityType: { id: ITEM_TYPE, isLocation: false },
      tags: i.tagIds.map((id) => ({ id, name: TAG_NAME })),
      attachments: i.attachments.map((a) => ({ id: a.id, title: a.title, primary: a.primary, type: "photo", mimeType: "image/jpeg" })),
      fields: [],
      archived: false,
    };
  };
  const writes = () => seen.filter((s) => s.method !== "GET" && s.method !== "HEAD");
  const api: HomeboxStub = {
    ...stub,
    seen,
    writes,
    unapproved: () => writes().filter((s) => s.kind !== "place"),
    items,
    garage: trees.get(COLLECTION_HOME)![0].id,
    down: false,
    uploadLimit: null,
    holdUploads: () => {
      let release = () => {};
      hold = new Promise<void>((ok) => (release = ok));
      return () => {
        hold = null;
        release();
      };
    },
    held: () => waiting,
  };
  return api;
}
