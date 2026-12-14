import { readFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import { startDropProxy } from "../stubs/dropProxy.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import type { RealHomebox, RealPerson } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import { approveAndSave, homebox, readyToSave, rows } from "./real.ts";
import type { Row } from "./real.ts";
import type { Env } from "./fixtures.ts";
import { largePicture, picture } from "../stubs/pictures.ts";
import { quickStart, resultsOf, seedSession, signInAs, useAi } from "./journey.ts";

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
  const me = await hb.newKey(hb.a); // a key of its own: this test deletes it, and the worker-shared one must stay
  const raw = async (key: string, path: string, tenant?: string, init: RequestInit = {}) =>
    fetch(`${hb.url}/api/v1${path}`, { ...init, headers: { authorization: `Bearer ${key}`, ...(tenant ? { "x-tenant": tenant } : {}), ...init.headers } });

  // What Homebox itself says, which whatsit relies on.
  const groups = (await (await raw(me.key, "/groups/all")).json()) as { id: string; name: string }[];
  expect(Array.isArray(groups)).toBe(true); // a bare list
  expect(groups.map((g) => g.id)).toEqual([me.collectionId]); // only the person's own collection
  const types = (await (await raw(me.key, "/entity-types", me.collectionId)).json()) as { isLocation: boolean }[];
  expect(Array.isArray(types) && types.some((t) => t.isLocation)).toBe(true);
  const tree = (await (await raw(me.key, "/entities/tree", me.collectionId)).json()) as unknown;
  expect(Array.isArray(tree)).toBe(true);
  expect((await raw(me.key, "/entities/tree", hb.b.collectionId)).status).toBe(403); // someone else's collection
  expect((await raw("hb_not-a-key", "/groups/all")).status).toBe(401);

  // whatsit, with the first person's key.
  await quickStart(page, env, { url: hb.url, key: me.key });
  const api = `${env.url}/api/v1`;
  const collections = (await (await page.request.get(`${api}/collections`)).json()) as { collections: { id: string; name: string }[]; stale: boolean };
  expect(collections.collections.map((c) => c.id)).toEqual([me.collectionId]);
  expect(collections.stale).toBe(false);
  const places = await page.request.get(`${api}/collections/${me.collectionId}/places`);
  expect(places.status()).toBe(200);
  const before = (await places.json()) as { name: string }[];
  expect(before.length).toBeGreaterThan(0); // Homebox starts with a few rooms

  // A new place is made in Homebox, and it is a location.
  const made = await page.request.post(`${api}/collections/${me.collectionId}/places`, { data: { name: "Shelf from the tests", parent_id: null } });
  expect(made.status()).toBe(201);
  const place = (await made.json()) as { id: string; name: string };
  const entity = (await (await raw(me.key, `/entities/${place.id}`, me.collectionId)).json()) as Entity;
  expect(entity.name).toBe("Shelf from the tests");
  expect(entity.entityType?.isLocation).toBe(true);
  const after = (await (await page.request.get(`${api}/collections/${me.collectionId}/places`)).json()) as { id: string }[];
  expect(after.map((p) => p.id)).toContain(place.id);
  expect((await page.request.post(`${api}/collections/${me.collectionId}/places`, { data: { name: "shelf  from the TESTS", parent_id: null } })).status()).toBe(409);

  // The other person cannot see or use the first person's collection through whatsit.
  const second = await browser.newContext({ reducedMotion: "reduce" });
  try {
    const other = await second.newPage();
    await signInAs(other, env, "bea", hb.b.key);
    const mine = (await (await other.request.get(`${api}/collections`)).json()) as { collections: { id: string }[] };
    expect(mine.collections.map((c) => c.id)).toEqual([hb.b.collectionId]);
    expect((await other.request.get(`${api}/collections/${me.collectionId}/places`)).status()).toBe(404);
    expect((await other.request.post(`${api}/collections/${me.collectionId}/places`, { data: { name: "Not hers", parent_id: null } })).status()).toBe(404);
  } finally {
    await second.close();
  }

  // The first person deletes the key in Homebox: whatsit asks for a new one.
  await hb.deleteKey(me);
  expect((await raw(me.key, "/groups/all")).status).toBe(401); // Homebox itself
  const gone = await page.request.get(`${api}/collections/${me.collectionId}/places`);
  expect(gone.status()).toBe(409);
  expect(((await gone.json()) as { error: { code: string } }).error.code).toBe("homebox_reconnect");
  await page.goto(`${env.url}/connections`);
  await expect(page.getByText("Needs a new key")).toBeVisible();
});

// -- saving to the real Homebox ----------------------------------------------------------------

test("save to the real Homebox @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Saver");
  const tag = (await homebox(hb, who, "POST", "/tags", { name: "Fasteners" })).json as { id: string }; // before whatsit first asks for the tags
  const { shot, place } = await readyToSave(page, env, who, hb.url, 2);
  const [first, second] = await rows(page, env, shot.sid);
  const edit = await page.request.patch(`${env.url}/api/v1/drafts/${first.id}`, {
    data: { revision: first.revision, name: "Wood screws", size: "M3×12", quantity: 4, serial_number: "SN-123", notes: "Box of four", tags: [tag.id] },
  });
  expect(edit.status(), await edit.text()).toBe(200);
  await approveAndSave(page, env, shot.sid);
  await expect.poll(async () => (await rows(page, env, shot.sid)).map((d) => d.state), { timeout: 60_000 }).toEqual(["saved", "saved"]);

  const fixture = JSON.parse(readFileSync(new URL("../../backend/tests/homebox_item_0271.json", import.meta.url), "utf8")) as Record<string, unknown>;
  for (const d of await rows(page, env, shot.sid)) {
    const id = /\/item\/([0-9a-f-]{36})$/.exec(d.homebox_url ?? "")?.[1];
    expect(id, "the link to the item").toBeTruthy();
    const item = (await homebox(hb, who, "GET", `/entities/${id}`)).json;
    expect(Object.keys(item).sort()).toEqual(Object.keys(fixture).sort()); // the shape the code was written against
    expect(item.parent.id).toBe(place.id);
    expect(item.location.id).toBe(place.id);
    expect(item.locationId).toBeUndefined(); // parentId alone placed it
    expect(item.description).not.toContain("whatsit:"); // the marker is gone
    if (item.attachments.length !== 2) {
      // Issue #6 watch: once, 1 attachment was seen where 2 were expected. Keep what the item and the saver hold.
      await test.info().attach("attachments", { body: JSON.stringify(item.attachments.map((a: any) => [a.title, a.primary])), contentType: "application/json" });
      await test.info().attach("save_steps", { body: await env.saveSteps(d.id), contentType: "application/json" });
    }
    expect(item.attachments).toHaveLength(2);
    const [crop, full] = [item.attachments.find((a: any) => a.title.endsWith("-crop.jpg")), item.attachments.find((a: any) => !a.title.endsWith("-crop.jpg"))];
    expect(crop?.primary).toBe(true);
    expect(full?.primary).toBe(false);
    if (d.id === first.id) {
      expect(item.name).toBe("Wood screws, M3×12");
      expect(item.quantity).toBe(4);
      expect(item.serialNumber).toBe("SN-123");
      expect(item.notes).toBe("Box of four");
      expect(item.tags.map((t: any) => t.id)).toEqual([tag.id]);
    } else {
      expect(d.id).toBe(second.id);
      expect(item.name).toMatch(/^Widget \d+$/);
    }
  }
  const all = (await homebox(hb, who, "GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc&includeArchived=true")).json.items as { parent?: { id: string } }[];
  expect(all.filter((i) => i.parent?.id === place.id)).toHaveLength(2); // each once
});

test("lost answer is adopted @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Lost");
  const proxy = await startDropProxy(hb.url);
  try {
    const { shot, place } = await readyToSave(page, env, who, proxy.url, 1);
    await approveAndSave(page, env, shot.sid);
    // The first create is made in Homebox and its answer never arrives: whatsit looks again only after 30 s.
    await expect.poll(() => proxy.dropped, { timeout: 30_000 }).toBe(1);
    await expect.poll(async () => (await rows(page, env, shot.sid))[0].problem, { timeout: 30_000 }).toBe("Can't reach Homebox. Trying again by itself.");
    await expect.poll(async () => (await rows(page, env, shot.sid))[0].state, { timeout: 80_000 }).toBe("saved");
    const here = ((await homebox(hb, who, "GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc&includeArchived=true")).json.items as any[]).filter((i) => i.parent?.id === place.id);
    expect(here).toHaveLength(1); // exactly one item
    expect(here[0].description).not.toContain("whatsit:");
    expect(here[0].attachments ?? (await homebox(hb, who, "GET", `/entities/${here[0].id}`)).json.attachments).toHaveLength(2);
    expect(proxy.itemCreates).toBe(1); // no second create was even tried
  } finally {
    await proxy.close();
  }
});

// Why put_body must read first and send everything back: a PUT that leaves `fields` out deletes them.
test("Homebox drops a custom field left out of a whole-item PUT @contract", async ({ realHomebox: hb }) => {
  test.setTimeout(120_000);
  const who = await hb.newPerson("Omits");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = (await call("POST", "/entities", { name: "Omit shelf", entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const id = (await call("POST", "/entities", { name: "Omit item", parentId: shelf, quantity: 1 })).json.id as string;
  const dropped = new Set(["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]);
  const putBody = (item: any, changes: object = {}) => ({
    ...Object.fromEntries(Object.entries(item).filter(([k]) => !dropped.has(k))),
    parentId: item.parent?.id,
    entityTypeId: item.entityType?.id,
    tagIds: item.tags.map((t: any) => t.id),
    ...changes,
  });
  let item = (await call("GET", `/entities/${id}`)).json;
  expect((await call("PUT", `/entities/${id}`, putBody(item, { fields: [{ name: "Colour", type: "text", textValue: "red" }] }))).status).toBe(200);
  item = (await call("GET", `/entities/${id}`)).json;
  expect(item.fields.map((f: any) => f.name)).toEqual(["Colour"]);
  const { fields: _gone, ...rest } = putBody(item) as Record<string, unknown>;
  expect((await call("PUT", `/entities/${id}`, rest)).status).toBe(200);
  expect(((await call("GET", `/entities/${id}`)).json).fields).toEqual([]);
});

// What the saving code assumes about 0.27.1, asked of the real thing. If a line here fails, Homebox
// answers differently from what whatsit expects: report it, do not bend the test.
test("Homebox answers what saving assumes @contract", async ({ realHomebox: hb }) => {
  test.setTimeout(120_000);
  const who = await hb.newPerson("Assumes");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const locationType = types.find((t) => t.isLocation)!.id;
  const shelf = async (name: string) => (await call("POST", "/entities", { name, entityTypeId: locationType })).json.id as string;
  const [one, two] = [await shelf("Assumed one"), await shelf("Assumed two")];
  const dropped = new Set(["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]);
  /** What put_body sends: everything but what is read-only, with the ids PUT wants. A hand copy: keep `dropped` in step with `_DROPPED` in homebox_client.py. */
  const putBody = (item: any, changes: object = {}) => ({
    ...Object.fromEntries(Object.entries(item).filter(([k]) => !dropped.has(k))),
    parentId: item.parent?.id,
    entityTypeId: item.entityType?.id,
    tagIds: item.tags.map((t: any) => t.id),
    ...changes,
  });

  // An item made with only parentId (no type, no locationId) is placed there, and a list row carries its description.
  const made = await call("POST", "/entities", { name: "Assumed item", description: "words\n\nwhatsit:0123456789abcdef", quantity: 3, parentId: one, tagIds: [] });
  expect(made.status).toBe(201);
  const id = made.json.id as string;
  let item = (await call("GET", `/entities/${id}`)).json;
  expect([item.parent.id, item.location.id, item.entityType.isLocation, item.locationId]).toEqual([one, one, false, undefined]);
  const newest = (await call("GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc&includeArchived=true")).json.items as any[];
  expect(newest[0].id).toBe(id);
  expect(newest[0].description).toContain("whatsit:0123456789abcdef");

  // Archived items are in that list only when asked for.
  const hidden = (await call("POST", "/entities", { name: "Assumed archived", description: "whatsit:archived", parentId: one, quantity: 1 })).json.id as string;
  expect((await call("PUT", `/entities/${hidden}`, putBody((await call("GET", `/entities/${hidden}`)).json, { archived: true }))).status).toBe(200);
  const withArchived = (await call("GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc&includeArchived=true")).json.items as any[];
  const without = (await call("GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc")).json.items as any[];
  expect(withArchived.map((i) => i.id)).toContain(hidden);
  expect(without.map((i) => i.id)).not.toContain(hidden);

  // PUT with parentId alone moves it; custom fields and the rest come back as they were.
  expect((await call("PUT", `/entities/${id}`, putBody(item, { parentId: two, fields: [{ name: "Colour", type: "text", textValue: "red" }] }))).status).toBe(200);
  item = (await call("GET", `/entities/${id}`)).json;
  expect([item.parent.id, item.location.id, item.locationId]).toEqual([two, two, undefined]);
  expect((await call("PUT", `/entities/${id}`, putBody(item, { name: "Assumed renamed", description: "words" }))).status).toBe(200);
  item = (await call("GET", `/entities/${id}`)).json;
  expect([item.name, item.description, item.quantity, item.fields.map((f: any) => [f.name, f.textValue])]).toEqual(["Assumed renamed", "words", 3, [["Colour", "red"]]]);

  // An item inside an item with a location of its own: put_body keeps locationId while GET has it, and the location survives.
  const child = (await call("POST", "/entities", { name: "Assumed child", parentId: id, quantity: 1 })).json.id as string;
  let inner = (await call("GET", `/entities/${child}`)).json;
  expect([inner.parent.id, inner.location.id, inner.locationId]).toEqual([id, two, undefined]); // inherited: no locationId in GET
  expect((await call("PUT", `/entities/${child}`, putBody(inner, { locationId: one }))).status).toBe(200);
  inner = (await call("GET", `/entities/${child}`)).json;
  expect([inner.parent.id, inner.location.id, inner.locationId]).toEqual([id, one, one]); // its own location now shows
  expect((await call("PUT", `/entities/${child}`, putBody(inner, { name: "Assumed child renamed" }))).status).toBe(200);
  inner = (await call("GET", `/entities/${child}`)).json;
  expect([inner.name, inner.location.id, inner.locationId]).toEqual(["Assumed child renamed", one, one]);

  // A place that was deleted: GET, POST under it and PUT to it all answer 404.
  const gone = await shelf("Assumed gone");
  expect((await call("DELETE", `/entities/${gone}`)).status).toBe(204);
  expect((await call("GET", `/entities/${gone}`)).status).toBe(404);
  expect((await call("POST", "/entities", { name: "Orphan", parentId: gone, quantity: 1 })).status).toBe(404);
  expect((await call("PUT", `/entities/${id}`, putBody(item, { parentId: gone }))).status).toBe(404);

  // Attachments: the `name` field is the title in GET, and `primary` is kept.
  const sent = async (name: string, primary: boolean) => {
    const form = new FormData();
    form.append("file", new Blob([Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBw==", "base64")], { type: "image/jpeg" }), name);
    form.append("name", name);
    form.append("type", "photo");
    form.append("primary", String(primary));
    return (await fetch(`${hb.url}/api/v1/entities/${id}/attachments`, { method: "POST", headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId }, body: form })).status;
  };
  expect([await sent("p1-crop.jpg", true), await sent("p1.jpg", false)]).toEqual([201, 201]);
  item = (await call("GET", `/entities/${id}`)).json;
  expect(item.attachments.map((a: any) => [a.title, a.primary]).sort()).toEqual([["p1-crop.jpg", true], ["p1.jpg", false]]);
});

test("the link to an item opens it in Homebox @contract", async ({ page, realHomebox: hb }) => {
  test.setTimeout(120_000);
  const who = await hb.newPerson("Linked");
  const types = (await homebox(hb, who, "GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = (await homebox(hb, who, "POST", "/entities", { name: "Linked shelf", entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const id = (await homebox(hb, who, "POST", "/entities", { name: "Linked item", parentId: shelf, quantity: 1 })).json.id as string;
  await page.goto(hb.url);
  await page.getByLabel(/email/i).fill(who.email);
  await page.getByLabel(/password/i).fill(who.password);
  await page.getByRole("button", { name: /login|sign in/i }).click();
  await expect(page).not.toHaveURL(/\/$/, { timeout: 30_000 });
  await page.goto(`${hb.url}/item/${id}`);
  await expect(page.getByText("Linked item").first()).toBeVisible({ timeout: 30_000 });
});

// -- finding and adding to items that are already there ------------------------------------------

/** put_body as saving sends it: everything but what is read-only, with the ids PUT wants. A hand copy, like the one above. */
function putBodyOf(item: any, changes: object = {}) {
  const dropped = new Set(["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]);
  return {
    ...Object.fromEntries(Object.entries(item).filter(([k]) => !dropped.has(k))),
    parentId: item.parent?.id,
    entityTypeId: item.entityType?.id,
    tagIds: item.tags.map((t: any) => t.id),
    ...changes,
  };
}

async function upload(hb: RealHomebox, who: RealPerson, id: string, name: string, primary: boolean) {
  const form = new FormData();
  form.append("file", new Blob([Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBw==", "base64")], { type: "image/jpeg" }), name);
  form.append("name", name);
  form.append("type", "photo");
  form.append("primary", String(primary));
  const r = await fetch(`${hb.url}/api/v1/entities/${id}/attachments`, { method: "POST", headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId }, body: form });
  expect(r.status).toBe(201);
}

test("search finds by serial and model @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Finder");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = (await call("POST", "/entities", { name: "Searchmark shelf", entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const found = async (query: string) => (await call("GET", `/entities?q=${encodeURIComponent(query)}&page=1&pageSize=10&includeArchived=true`)).json as { items: any[]; total: number };

  const made = (await call("POST", "/entities", { name: "Plain gadget", parentId: shelf, quantity: 1 })).json.id as string;
  expect((await call("PUT", `/entities/${made}`, putBodyOf((await call("GET", `/entities/${made}`)).json, { serialNumber: "SERIALZX81", modelNumber: "MODELQW42", manufacturer: "Makerco" }))).status).toBe(200);
  const opened = (await call("GET", `/entities/${made}`)).json;
  expect([opened.serialNumber, opened.modelNumber, opened.manufacturer]).toEqual(["SERIALZX81", "MODELQW42", "Makerco"]);

  // By serial and by model, though neither is in the name; the row has neither (the item opened has both).
  for (const term of ["SERIALZX81", "MODELQW42"]) {
    const row = (await found(term)).items.find((i) => i.id === made);
    expect(row, `a search for ${term} finds it`).toBeTruthy();
    test.info().annotations.push({ type: "row keys", description: Object.keys(row).sort().join(",") });
    expect(row.serialNumber ?? "", "a search row lacks the serial").toBe("");
    expect(row.modelNumber ?? "", "a search row lacks the model").toBe("");
  }

  // The page-size parameter: pageSize is read, and the total says how many matched.
  for (const n of [1, 2, 3]) await call("POST", "/entities", { name: `Pagesize thing ${n}`, parentId: shelf, quantity: 1 });
  const paged = await found("Pagesize");
  expect(paged.items).toHaveLength(3);
  const one = (await call("GET", "/entities?q=Pagesize&page=1&pageSize=1&includeArchived=true")).json;
  expect([one.items.length, one.total]).toEqual([1, 3]);
  const limited = (await call("GET", "/entities?q=Pagesize&page=1&limit=1&includeArchived=true")).json;
  expect(limited.items, "limit is not the parameter, all rows come back").toHaveLength(3);

  // Archived items appear with includeArchived=true, not without.
  const hidden = (await call("POST", "/entities", { name: "Archivedmark thing", parentId: shelf, quantity: 1 })).json.id as string;
  expect((await call("PUT", `/entities/${hidden}`, putBodyOf((await call("GET", `/entities/${hidden}`)).json, { archived: true }))).status).toBe(200);
  const withIt = ((await call("GET", "/entities?q=Archivedmark&page=1&pageSize=10&includeArchived=true")).json.items as any[]).map((i) => i.id);
  const without = ((await call("GET", "/entities?q=Archivedmark&page=1&pageSize=10")).json.items as any[]).map((i) => i.id);
  expect([withIt.includes(hidden), without.includes(hidden)]).toEqual([true, false]);

  // Places in the search: named like an item, does the shelf come back, and how does its row say what it is?
  await call("POST", "/entities", { name: "Searchmark item", parentId: shelf, quantity: 1 });
  const rows = (await call("GET", "/entities?q=Searchmark&page=1&pageSize=10&includeArchived=true")).json.items as any[];
  const place = rows.find((r) => r.id === shelf);
  expect(rows.some((r) => r.name === "Searchmark item")).toBe(true);
  expect(place, "a shelf named like an item is not in a search").toBeUndefined();

  // Through whatsit: the picker's search finds it by serial, leaves places out, and names the item's place.
  await quickStart(page, env, { url: hb.url, key: who.key });
  const shot = await seedSession(page, env, [], { collection: who.collectionId });
  const hits = async (q: string) => (await (await page.request.get(`${env.url}/api/v1/sessions/${shot.sid}/items`, { params: { q } })).json()) as { id: string; name: string; place: string }[];
  expect((await hits("SERIALZX81")).map((h) => [h.id, h.place])).toEqual([[made, "Searchmark shelf"]]);
  expect((await hits("Searchmark")).map((h) => h.id)).not.toContain(shelf);
});

test("new tag and photos on an existing item @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(240_000);
  const who = await hb.newPerson("Adder");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = async (name: string) => (await call("POST", "/entities", { name, entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const [one, two] = [await shelf("Adder one"), await shelf("Adder two")];

  // An item inside an item, with a location of its own: the case where leaving locationId out of a PUT would move it.
  const outer = (await call("POST", "/entities", { name: "Adder case", parentId: one, quantity: 1 })).json.id as string;
  const inner = (await call("POST", "/entities", { name: "Adder hammer", parentId: outer, quantity: 3, description: "Steel head." })).json.id as string;
  expect((await call("PUT", `/entities/${inner}`, putBodyOf((await call("GET", `/entities/${inner}`)).json, { locationId: two, serialNumber: "SN-ADD" }))).status).toBe(200);
  await upload(hb, who, inner, "old.jpg", true);
  const before = (await call("GET", `/entities/${inner}`)).json;
  expect([before.location.id, before.locationId, before.quantity]).toEqual([two, two, 3]);

  const proxy = await startDropProxy(hb.url, "tag"); // the answer to the first new tag is lost
  try {
    const { shot } = await readyToSave(page, env, who, proxy.url, 2);
    const checked = async () => ((await resultsOf(page, env, shot.sid)) as unknown as { drafts: (Row & { checks: string[] })[] }).drafts;
    await expect.poll(async () => (await checked()).filter((d) => d.checks.includes("unchecked")).length, { timeout: 60_000 }).toBe(0);
    const [first, second] = await rows(page, env, shot.sid);
    const patch = await page.request.patch(`${env.url}/api/v1/drafts/${first.id}`, { data: { revision: first.revision, new_tags: ["Adder tag"] } });
    expect(patch.status(), await patch.text()).toBe(200);
    const edit = await page.request.patch(`${env.url}/api/v1/drafts/${second.id}`, { data: { revision: second.revision, quantity: 2 } });
    expect(edit.status(), await edit.text()).toBe(200);
    const fresh = (await rows(page, env, shot.sid)).find((d) => d.id === second.id)!;
    const aim = await page.request.post(`${env.url}/api/v1/drafts/${second.id}/target`, { data: { revision: fresh.revision, item_id: inner, add_quantity: true } });
    expect(aim.status(), await aim.text()).toBe(200);
    await approveAndSave(page, env, shot.sid);
    await expect.poll(async () => (await rows(page, env, shot.sid)).map((d) => d.state), { timeout: 90_000 }).toEqual(["saved", "saved"]);

    // The tag: made once though its first answer was lost; the new item has it.
    const tags = (await call("GET", "/tags")).json as { id: string; name: string }[];
    expect(tags.filter((t) => t.name === "Adder tag")).toHaveLength(1);
    expect(proxy.dropped).toBe(1);
    const tagged = (await call("GET", "/entities?page=1&pageSize=100&orderBy=createdAt&orderDirection=desc&includeArchived=true")).json.items as any[];
    const mine = tagged.filter((i) => i.name !== "Adder hammer" && i.name !== "Adder case" && i.parent?.id !== undefined && i.tags?.some((t: any) => t.name === "Adder tag"));
    expect(mine).toHaveLength(1);

    // The item that was there: photos added without taking the primary, quantity up by 2, nothing else changed, location kept.
    const after = (await call("GET", `/entities/${inner}`)).json;
    expect(after.attachments).toHaveLength(3);
    expect(after.attachments.filter((a: any) => a.primary).map((a: any) => a.title)).toEqual(["old.jpg"]);
    expect([after.quantity, after.name, after.description, after.serialNumber, after.parent.id]).toEqual([5, "Adder hammer", "Steel head.", "SN-ADD", outer]);
    expect([after.location.id, after.locationId]).toEqual([two, two]);
  } finally {
    await proxy.close();
  }
});

// -- photos that arrive together ----------------------------------------------------------------

// Known issue in Homebox 0.27.1: when uploads overlap, about half are answered 201 and never kept,
// whatever their bytes and whichever item they are for (one at a time they are always kept).
// whatsit sends its photos one at a time and sends again any the item does not list (see
// saving.py); this probe keeps the cause on record. It is flaky by nature (Homebox drops a
// nondeterministic share), so it runs only on request: `E2E_PROBE=1 npx playwright test --project probe`.
// It passes when Homebox keeps every photo and fails when it drops some. The cause is in Homebox 0.27.1.
test("identical photos on two items at once are both kept @probe", async ({ realHomebox: hb }, testInfo) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Twins");
  const sizes = { crop: picture(0), full: largePicture() };
  const send = async (itemId: string, name: string, bytes: Buffer) => {
    const form = new FormData();
    form.append("file", new Blob([new Uint8Array(bytes)], { type: "image/jpeg" }), name);
    form.append("name", name);
    form.append("type", "photo");
    form.append("primary", "false");
    const res = await fetch(`${hb.url}/api/v1/entities/${itemId}/attachments`, {
      method: "POST",
      headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId },
      body: form,
    });
    return res.status;
  };
  const dropped: string[] = [];
  for (let round = 0; round < 5; round++) {
    const items: string[] = [];
    for (const n of ["A", "B"]) {
      const made = await homebox(hb, who, "POST", "/entities", { name: `Twin ${round}${n}` });
      expect(made.status, JSON.stringify(made.json)).toBeLessThan(300);
      items.push(made.json.id);
    }
    for (const [kind, bytes] of Object.entries(sizes)) {
      const name = `${kind}-${round}.jpg`;
      const answers = await Promise.all(items.map((id) => send(id, name, bytes)));
      expect(answers.every((s) => s < 300), `answers ${answers}`).toBe(true);
      for (const id of items) {
        const item = (await homebox(hb, who, "GET", `/entities/${id}`)).json;
        if (!item.attachments.some((a: any) => a.title === name)) dropped.push(`round ${round} ${kind} item ${id}`);
      }
    }
  }
  if (dropped.length) await testInfo.attach("homebox-log", { body: await hb.logs(), contentType: "text/plain" });
  expect(dropped, "uploads Homebox answered but did not keep").toEqual([]);
});
