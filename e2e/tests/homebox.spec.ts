import { dockerAvailable } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import { quickStart, signInAs } from "./journey.ts";

const haveDocker = await dockerAvailable();
// Needs Docker to start the real Homebox. On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

interface Entity {
  id: string;
  name: string;
  entityType?: { isLocation: boolean };
}

test("whatsit and the real Homebox agree on collections, places and keys @contract", async ({ page, env, browser, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const raw = async (key: string, path: string, tenant?: string, init: RequestInit = {}) =>
    fetch(`${hb.url}/api/v1${path}`, { ...init, headers: { authorization: `Bearer ${key}`, ...(tenant ? { "x-tenant": tenant } : {}), ...init.headers } });

  // What Homebox itself says, which whatsit relies on.
  const groups = (await (await raw(hb.a.key, "/groups/all")).json()) as { id: string; name: string }[];
  expect(Array.isArray(groups)).toBe(true); // a bare list
  expect(groups.map((g) => g.id)).toEqual([hb.a.collectionId]); // only the person's own collection
  const types = (await (await raw(hb.a.key, "/entity-types", hb.a.collectionId)).json()) as { isLocation: boolean }[];
  expect(Array.isArray(types) && types.some((t) => t.isLocation)).toBe(true);
  const tree = (await (await raw(hb.a.key, "/entities/tree", hb.a.collectionId)).json()) as unknown;
  expect(Array.isArray(tree)).toBe(true);
  expect((await raw(hb.a.key, "/entities/tree", hb.b.collectionId)).status).toBe(403); // someone else's collection
  expect((await raw("hb_not-a-key", "/groups/all")).status).toBe(401);

  // whatsit, with the first person's key.
  await quickStart(page, env, { url: hb.url, key: hb.a.key });
  const api = `${env.url}/api/v1`;
  const collections = (await (await page.request.get(`${api}/collections`)).json()) as { collections: { id: string; name: string }[]; stale: boolean };
  expect(collections.collections.map((c) => c.id)).toEqual([hb.a.collectionId]);
  expect(collections.stale).toBe(false);
  const places = await page.request.get(`${api}/collections/${hb.a.collectionId}/places`);
  expect(places.status()).toBe(200);
  const before = (await places.json()) as { name: string }[];
  expect(before.length).toBeGreaterThan(0); // Homebox starts with a few rooms

  // A new place is made in Homebox, and it is a location.
  const made = await page.request.post(`${api}/collections/${hb.a.collectionId}/places`, { data: { name: "Shelf from the tests", parent_id: null } });
  expect(made.status()).toBe(201);
  const place = (await made.json()) as { id: string; name: string };
  const entity = (await (await raw(hb.a.key, `/entities/${place.id}`, hb.a.collectionId)).json()) as Entity;
  expect(entity.name).toBe("Shelf from the tests");
  expect(entity.entityType?.isLocation).toBe(true);
  const after = (await (await page.request.get(`${api}/collections/${hb.a.collectionId}/places`)).json()) as { id: string }[];
  expect(after.map((p) => p.id)).toContain(place.id);
  expect((await page.request.post(`${api}/collections/${hb.a.collectionId}/places`, { data: { name: "shelf  from the TESTS", parent_id: null } })).status()).toBe(409);

  // The other person cannot see or use the first person's collection through whatsit.
  const second = await browser.newContext({ reducedMotion: "reduce" });
  try {
    const other = await second.newPage();
    await signInAs(other, env, "bea", hb.b.key);
    const mine = (await (await other.request.get(`${api}/collections`)).json()) as { collections: { id: string }[] };
    expect(mine.collections.map((c) => c.id)).toEqual([hb.b.collectionId]);
    expect((await other.request.get(`${api}/collections/${hb.a.collectionId}/places`)).status()).toBe(404);
    expect((await other.request.post(`${api}/collections/${hb.a.collectionId}/places`, { data: { name: "Not hers", parent_id: null } })).status()).toBe(404);
  } finally {
    await second.close();
  }

  // The first person deletes the key in Homebox: whatsit asks for a new one.
  await hb.deleteKey(hb.a);
  expect((await raw(hb.a.key, "/groups/all")).status).toBe(401); // Homebox itself
  const gone = await page.request.get(`${api}/collections/${hb.a.collectionId}/places`);
  expect(gone.status()).toBe(409);
  expect(((await gone.json()) as { error: { code: string } }).error.code).toBe("homebox_reconnect");
  await page.goto(`${env.url}/connections`);
  await expect(page.getByText("Needs a new key")).toBeVisible();
});
