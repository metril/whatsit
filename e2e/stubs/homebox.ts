import { randomUUID } from "node:crypto";
import { subjectPicture } from "./pictures.ts";
import { json, listen, readBody } from "./listen.ts";
import type { Stub } from "./listen.ts";

export const HOMEBOX_TOKEN = "homebox-key-for-tests";
export const HOMEBOX_ACCOUNT = "Hana Homebox";
/** A second person with a collection of her own. */
export const HOMEBOX_TOKEN_B = "homebox-key-b-for-tests";
export const HOMEBOX_ACCOUNT_B = "Ben Homebox";
/** A third person who is a member of the same collection as the first (Home). */
export const HOMEBOX_TOKEN_HOME = "homebox-key-home-for-tests";
export const HOMEBOX_ACCOUNT_HOME = "Hugo Homebox";
export const COLLECTION_HOME = "c0000000-0000-4000-8000-0000000000a1";
export const COLLECTION_SHED = "c0000000-0000-4000-8000-0000000000a2";

const PEOPLE: Record<string, { name: string; collection: { id: string; name: string } }> = {
  [HOMEBOX_TOKEN]: { name: HOMEBOX_ACCOUNT, collection: { id: COLLECTION_HOME, name: "Home" } },
  [HOMEBOX_TOKEN_B]: { name: HOMEBOX_ACCOUNT_B, collection: { id: COLLECTION_SHED, name: "Shed" } },
  [HOMEBOX_TOKEN_HOME]: { name: HOMEBOX_ACCOUNT_HOME, collection: { id: COLLECTION_HOME, name: "Home" } },
};
/** Tags of the collection; the AI is sent their names and never their ids. */
export const TAG_NAME = "Fasteners";
export const TAG_ID = "7a600000-0000-4000-8000-0000000000f1";
const TAGS_AT_START = [{ id: TAG_ID, name: TAG_NAME }];
/** How an item with nothing filled in shows its purchase and warranty fields. */
const EMPTY_PURCHASE = { purchaseFrom: "", purchasePrice: 0, purchaseDate: "", warrantyExpires: "", warrantyDetails: "" };
const LOCATION_TYPE = "11f49f50-6f77-456a-9688-b90c476d2d33";
const ITEM_TYPE = "11f49f50-6f77-456a-9688-b90c476d2d34";

export interface Seen {
  method: string;
  path: string;
  tenant: string | null;
  /** A POST to /entities: a new place (a location type) or a new item; a POST to /tags is a tag. */
  kind?: "place" | "item" | "tag" | "link";
  /** The JSON of a PUT or a link, as it was sent. */
  body?: Record<string, any>;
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
  purchaseFrom: string;
  purchasePrice: number;
  purchaseDate: string;
  warrantyExpires: string;
  warrantyDetails: string;
  /** Set for items that show where they are as a `locationId`, which a PUT must send back. */
  locationId?: string;
  /** Homebox gives every item made through its API the next number of its collection, like "000-001". */
  assetId?: string;
  attachments: { id: string; title: string; primary: boolean; bytes: number; type?: string; path?: string }[];
  /** Custom fields, as Homebox keeps them: a PUT replaces the list, and a field without an id is given one. */
  fields?: { id: string; name: string; type: string; textValue: string }[];
  /** How many PUTs it has had. */
  puts: number;
  /** An archived item stays out of ordinary searches, as in Homebox. */
  archived?: boolean;
}

export type SeedItem = Partial<Omit<StubItem, "attachments" | "puts" | "id" | "assetId">> & { name: string; parentId: string; attachments?: { title: string; primary: boolean }[] };

export interface HomeboxStub extends Stub {
  /** Every request, in order. */
  seen: Seen[];
  /** Every request that could change something in Homebox. */
  writes: () => Seen[];
  /** Writes that are not a new place: none may ever happen unless a test allows saving. */
  unapproved: () => Seen[];
  /** The items made so far, oldest first. */
  items: StubItem[];
  /** An item that was there before the test began: no request is recorded for it. */
  seed: (item: SeedItem) => StubItem;
  /** A place that was there before the test began, under `parentId` (or at the top): no request is recorded for it. */
  place: (name: string, parentId?: string) => string;
  /** The tags of the collection, with the ones made since the start. */
  tags: { id: string; name: string }[];
  /** The ids of items deleted through the API, in order. */
  deleted: string[];
  /** The barcodes asked about, in order; the stub knows none of them (204). */
  barcodes: string[];
  /** How many tags were made through the API. */
  tagCreates: number;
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
  const assets = new Map<string, number>();
  const tags = TAGS_AT_START.map((t) => ({ ...t }));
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
    // A create is told place from item before it is recorded, so that a test that sees it can tell which it is.
    const created = method === "POST" && url.pathname === "/api/v1/entities" ? await readBody(req) : null;
    if (created !== null) {
      let type: string | undefined; // a body that is not JSON is still a write: it counts as an item
      try {
        type = (JSON.parse(created) as { entityTypeId?: string }).entityTypeId;
      } catch {
        type = undefined;
      }
      entry.kind = type === LOCATION_TYPE ? "place" : "item";
    }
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
    if (url.pathname === "/api/v1/tags" && method === "GET") return json(res, 200, tags);
    if (url.pathname === "/api/v1/tags" && method === "POST") {
      entry.kind = "tag";
      const { name } = JSON.parse(await readBody(req)) as { name: string };
      const made = { id: randomUUID(), name };
      tags.push(made);
      api.tagCreates += 1;
      return json(res, 201, made);
    }
    if (url.pathname === "/api/v1/products/search-from-barcode" && method === "GET") {
      api.barcodes.push(url.searchParams.get("productEAN") ?? "");
      res.statusCode = 204; // no product known: "nothing", not trouble
      return void res.end();
    }
    if (url.pathname === "/api/v1/entity-types" && method === "GET") {
      return json(res, 200, [
        { id: ITEM_TYPE, name: "Item", isLocation: false },
        { id: LOCATION_TYPE, name: "Location", isLocation: true },
      ]);
    }
    const entityId = /^\/api\/v1\/entities\/([0-9a-f-]{36})(\/attachments)?$/.exec(url.pathname);
    const known = (id: string) => find(tree, id) !== undefined || items.some((i) => i.id === id);
    if (url.pathname === "/api/v1/entities" && method === "POST") {
      const body = JSON.parse(created ?? "{}") as { name: string; parentId?: string; entityTypeId?: string } & Partial<StubItem>;
      if (body.entityTypeId === LOCATION_TYPE) {
        const made: Node = { id: randomUUID(), name: body.name, type: "location", children: [] };
        (body.parentId ? (find(tree, body.parentId)?.children ?? tree) : tree).push(made);
        return json(res, 201, { id: made.id, name: made.name });
      }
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
        ...EMPTY_PURCHASE,
        assetId: assetFor(tenant),
        attachments: [],
        puts: 0,
      };
      items.push(made);
      return json(res, 201, shown(made));
    }
    if (url.pathname === "/api/v1/entities" && method === "GET") {
      // A search finds by name, serial, model, maker and notes, as Homebox does; its rows lack the serial, model and maker.
      const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
      const size = Math.min(Number(url.searchParams.get("pageSize")) || 100, 100);
      const hit = (i: StubItem) => !q || [i.name, i.description, i.serialNumber, i.modelNumber, i.manufacturer, i.notes].some((f) => f.toLowerCase().includes(q));
      const withArchived = url.searchParams.get("includeArchived") === "true";
      // `parentIds` (repeated) matches only the place an item is directly in, as Homebox does.
      const inPlaces = url.searchParams.getAll("parentIds");
      const page = Math.max(Number(url.searchParams.get("page")) || 1, 1);
      const rows = [...items].reverse().filter((i) => hit(i) && (withArchived || !i.archived) && (inPlaces.length === 0 || inPlaces.includes(i.parentId))).map((i) => {
        const { serialNumber: _s, modelNumber: _m, manufacturer: _f, ...row } = shown(i);
        return row;
      });
      return json(res, 200, { page, pageSize: size, total: rows.length, items: rows.slice((page - 1) * size, page * size) });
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
      entry.body = body;
      if (!item) return json(res, 404, { error: "Not Found" });
      if (body.parentId && !known(body.parentId)) return json(res, 404, { error: "Not Found" });
      // A PUT replaces the whole item, as Homebox does: what the body leaves out goes back to its default.
      const defaults = { name: "", description: "", quantity: 1, parentId: "", manufacturer: "", modelNumber: "", serialNumber: "", notes: "", tagIds: [] as string[], ...EMPTY_PURCHASE };
      for (const [k, fallback] of Object.entries(defaults)) Object.assign(item, { [k]: (body as Record<string, unknown>)[k] ?? fallback });
      if (item.locationId !== undefined) item.locationId = body.locationId ?? "";
      item.fields = ((body as { fields?: { id?: string; name: string; type?: string; textValue?: string }[] }).fields ?? []).map((f) => ({ id: f.id ?? randomUUID(), name: f.name, type: f.type ?? "text", textValue: f.textValue ?? "" }));
      item.puts += 1;
      return json(res, 200, shown(item));
    }
    if (entityId && !entityId[2] && method === "DELETE") {
      const at = items.findIndex((i) => i.id === entityId[1]);
      if (at < 0) return json(res, 404, { error: "Not Found" });
      items.splice(at, 1);
      api.deleted.push(entityId[1]);
      res.statusCode = 204;
      return void res.end();
    }
    const download = /^\/api\/v1\/entities\/([0-9a-f-]{36})\/attachments\/([0-9a-f-]{36})$/.exec(url.pathname);
    if (download && method === "GET") {
      const file = items.find((i) => i.id === download[1])?.attachments.find((a) => a.id === download[2]);
      if (!file) return json(res, 404, { error: "Not Found" });
      res.setHeader("content-type", "image/png");
      return void res.end(subjectPicture(64));
    }
    const external = /^\/api\/v1\/entities\/([0-9a-f-]{36})\/attachments\/external$/.exec(url.pathname);
    if (external && method === "POST") {
      entry.kind = "link";
      const body = JSON.parse(await readBody(req)) as { source_type?: string; external_id?: string; title?: string; attachment_type?: string };
      entry.body = body;
      const item = items.find((i) => i.id === external[1]);
      if (!item) return json(res, 404, { error: "Not Found" });
      if (body.source_type !== "link" || !body.external_id || !body.title) return json(res, 422, { error: "bad link" });
      item.attachments.push({ id: randomUUID(), title: body.title, primary: false, bytes: 0, type: body.attachment_type ?? "attachment", path: body.external_id });
      return json(res, 201, shown(item));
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
  const assetFor = (tenant: string | null) => {
    const n = (assets.get(tenant ?? "") ?? 0) + 1;
    assets.set(tenant ?? "", n);
    return `000-${String(n).padStart(3, "0")}`;
  };
  const shown = (i: StubItem) => {
    // Homebox says an item inside another item is `parent`: the outer item, and `location`: the place the outer one is in.
    const inside = items.find((x) => x.id === i.parentId);
    const spot = (x: StubItem): StubItem => (items.find((o) => o.id === x.parentId) ? spot(items.find((o) => o.id === x.parentId)!) : x);
    const home = inside ? spot(inside).parentId : i.parentId;
    const place = [...trees.values()].map((t) => find(t, home)).find((n) => n !== undefined);
    const where = place ? { id: place.id, name: place.name } : { id: home, name: "" };
    const outer = inside ? { id: inside.id, name: inside.name } : where;
    return {
      id: i.id,
      name: i.name,
      description: i.description,
      quantity: i.quantity,
      manufacturer: i.manufacturer,
      modelNumber: i.modelNumber,
      serialNumber: i.serialNumber,
      notes: i.notes,
      purchaseFrom: i.purchaseFrom,
      purchasePrice: i.purchasePrice,
      purchaseDate: i.purchaseDate,
      warrantyExpires: i.warrantyExpires,
      warrantyDetails: i.warrantyDetails,
      ...(i.locationId !== undefined ? { locationId: i.locationId } : {}),
      assetId: i.assetId ?? "",
      parent: outer,
      location: where,
      entityType: { id: ITEM_TYPE, isLocation: false },
      tags: i.tagIds.map((id) => ({ id, name: tags.find((t) => t.id === id)?.name ?? "" })),
      attachments: i.attachments.map((a) => ({ id: a.id, title: a.title, primary: a.primary, type: a.type ?? "photo", mimeType: a.path ? "link/url" : "image/jpeg", ...(a.path ? { path: a.path } : {}) })),
      fields: i.fields ?? [],
      archived: i.archived ?? false,
    };
  };
  const writes = () => seen.filter((s) => s.method !== "GET" && s.method !== "HEAD");
  const api: HomeboxStub = {
    ...stub,
    seen,
    writes,
    unapproved: () => writes().filter((s) => s.kind !== "place"),
    items,
    tags,
    tagCreates: 0,
    deleted: [],
    barcodes: [],
    seed: (item) => {
      const made: StubItem = {
        description: "", quantity: 1, manufacturer: "", modelNumber: "", serialNumber: "", notes: "", tagIds: [], ...EMPTY_PURCHASE,
        ...item,
        id: randomUUID(),
        attachments: (item.attachments ?? []).map((a) => ({ id: randomUUID(), ...a, bytes: 0 })),
        puts: 0,
      };
      items.push(made);
      return made;
    },
    place: (name, parentId) => {
      const made: Node = { id: randomUUID(), name, type: "location", children: [] };
      (parentId ? (find(trees.get(COLLECTION_HOME)!, parentId)?.children ?? trees.get(COLLECTION_HOME)!) : trees.get(COLLECTION_HOME)!).push(made);
      return made.id;
    },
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
