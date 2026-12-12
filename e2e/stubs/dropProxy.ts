import { readBody, listen } from "./listen.ts";
import type { Stub } from "./listen.ts";

export interface DropProxy extends Stub {
  /** Requests passed on to Homebox, in order. */
  forwarded: { method: string; path: string }[];
  /** How many answers were swallowed. */
  dropped: number;
  /** Items asked for (a create with no entity type; a new place has one), swallowed or not. */
  itemCreates: number;
}

/**
 * Passes every request on to the real Homebox and returns its answer, except that the answer to the
 * first create of an item is thrown away and the connection cut: Homebox made the item, whatsit never
 * heard. That is the one case where a retry could make a second item.
 */
export async function startDropProxy(target: string): Promise<DropProxy> {
  const forwarded: DropProxy["forwarded"] = [];
  const state = { swallow: true };
  const stub = await listen(async (req, res, url) => {
    const method = req.method ?? "GET";
    const body = method === "GET" || method === "HEAD" ? undefined : Buffer.from(await readBody(req, "latin1"), "latin1");
    forwarded.push({ method, path: url.pathname });
    const headers: Record<string, string> = {};
    for (const k of ["authorization", "x-tenant", "content-type"]) if (typeof req.headers[k] === "string") headers[k] = req.headers[k];
    const upstream = await fetch(`${target}${url.pathname}${url.search}`, { method, headers, body });
    const answer = Buffer.from(await upstream.arrayBuffer());
    const item = method === "POST" && url.pathname === "/api/v1/entities" && !(JSON.parse(body?.toString() ?? "{}") as { entityTypeId?: string }).entityTypeId;
    if (item) api.itemCreates += 1;
    if (state.swallow && item) {
      state.swallow = false;
      api.dropped += 1;
      return void req.socket.destroy();
    }
    res.writeHead(upstream.status, { "content-type": upstream.headers.get("content-type") ?? "application/json" });
    res.end(answer);
  });
  const api: DropProxy = { ...stub, forwarded, dropped: 0, itemCreates: 0 };
  return api;
}
