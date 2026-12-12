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

export interface Seen {
  method: string;
  path: string;
  tenant: string | null;
}

export interface HomeboxStub extends Stub {
  /** Every request, in order. */
  seen: Seen[];
  /** Every request that could change something in Homebox. */
  writes: () => Seen[];
  /** Writes that are not a new place: none may ever happen. */
  unapproved: () => Seen[];
}

interface Node {
  id: string;
  name: string;
  type: "location";
  children: Node[];
}

/**
 * Homebox as whatsit sees it: who the key belongs to, the collections it reaches, a tree of places
 * and the one write whatsit may make, a new place. It remembers every request, and answers any other
 * write with an error so that a test can fail on it.
 */
export async function startHomebox(): Promise<HomeboxStub> {
  const seen: Seen[] = [];
  const trees = new Map<string, Node[]>([
    [COLLECTION_HOME, [{ id: randomUUID(), name: "Garage", type: "location", children: [] }]],
    [COLLECTION_SHED, []],
  ]);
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
    seen.push({ method, path: url.pathname, tenant });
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
        { id: randomUUID(), name: "Item", isLocation: false },
        { id: LOCATION_TYPE, name: "Location", isLocation: true },
      ]);
    }
    if (url.pathname === "/api/v1/entities" && method === "POST") {
      const body = JSON.parse(await readBody(req)) as { name: string; parentId?: string };
      const made: Node = { id: randomUUID(), name: body.name, type: "location", children: [] };
      (body.parentId ? (find(tree, body.parentId)?.children ?? tree) : tree).push(made);
      return json(res, 201, { id: made.id, name: made.name });
    }
    json(res, method === "GET" ? 404 : 500, { error: "not something whatsit may do" });
  });
  const writes = () => seen.filter((s) => s.method !== "GET" && s.method !== "HEAD");
  const isNewPlace = (s: Seen) => s.method === "POST" && s.path === "/api/v1/entities";
  return { ...stub, seen, writes, unapproved: () => writes().filter((s) => !isNewPlace(s)) };
}
