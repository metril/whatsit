import { AxeBuilder } from "@axe-core/playwright";
import type { Locator, Page, TestInfo } from "@playwright/test";
import { COLLECTION_HOME, HOMEBOX_TOKEN_HOME, TAG_ID } from "../stubs/homebox.ts";
import type { StubItem } from "../stubs/homebox.ts";
import { largePicture } from "../stubs/pictures.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { priceAi, quickStart, signInAs, useAi } from "./journey.ts";
import { homebox } from "./real.ts";

const haveDocker = await dockerAvailable();
// Needs Docker for the app's image (and, for @contract, the real Homebox). On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

const TOOLS_ID = "7a600000-0000-4000-8000-0000000000f2";

/** A garage with a badly named drill (it has a photo and another tag), a hammer with no description, and an item that is fine. */
function stocked(env: Env) {
  const hb = env.homebox;
  hb.tags.push({ id: TOOLS_ID, name: "Tools" });
  const img = hb.seed({ name: "IMG_0412", parentId: hb.garage, locationId: hb.garage, tagIds: [TOOLS_ID], attachments: [{ title: "photo.jpg", primary: true }] });
  const hammer = hb.seed({ name: "Claw hammer", parentId: hb.garage, tagIds: [TAG_ID] });
  const level = hb.seed({ name: "Spirit level", parentId: hb.garage, description: "Level, 60 cm", tagIds: [TAG_ID] });
  return { img, hammer, level };
}

async function ready(page: Page, env: Env) {
  await quickStart(page, env);
  await useAi(page, env);
  const found = stocked(env);
  await page.goto(`${env.url}/tidy`);
  await expect(page.getByRole("heading", { name: "Tidy", level: 1 })).toBeVisible();
  return found;
}

const card = (page: Page, name: string): Locator => page.locator("li.tidy-card").filter({ has: page.getByRole("heading", { name, level: 3 }) });
const puts = (env: Env) => env.homebox.seen.filter((s) => s.method === "PUT");

/** Show the items, keep them all ticked, and press Suggest. */
async function suggest(page: Page, opts: { places?: boolean } = {}) {
  await page.getByRole("button", { name: "Show items" }).click();
  await expect(page.getByRole("heading", { name: "Items to tidy" })).toBeVisible();
  if (opts.places) await page.getByLabel("Suggest places").check();
  await page.getByRole("button", { name: "Suggest", exact: true }).click();
  await expect(page).toHaveURL(/\/tidy\/[0-9a-f-]{36}$/);
}

async function suggested(page: Page) {
  await suggest(page);
  await expect(page.getByRole("heading", { name: "Suggestions" })).toBeVisible();
  await expect(card(page, "IMG_0412").getByLabel("Description", { exact: true })).toBeEnabled(); // the fresh read has arrived
}

test("pick, suggest, tick, save, undo", async ({ page, env }) => {
  env.allowSaves();
  const { img } = await ready(page, env);
  await suggested(page);
  const drill = card(page, "IMG_0412");
  await drill.getByLabel("Name", { exact: true }).check();
  await drill.getByLabel("Fasteners").check();
  await drill.getByRole("button", { name: "Save ticked" }).click();
  await expect(drill.locator(".tidy-saved")).toContainText("Saved");
  await expect(drill.getByRole("heading", { level: 3 })).toBeFocused();

  expect(puts(env), "one PUT").toHaveLength(1);
  const body = puts(env)[0].body as Record<string, unknown>;
  expect(body.name).toBe("Cordless drill");
  expect(body.parentId, "the place is kept").toBe(env.homebox.garage);
  expect(body.locationId, "locationId is sent back").toBe(env.homebox.garage);
  expect(body.tagIds, "the other tags are kept").toEqual([TOOLS_ID, TAG_ID]);
  expect(body.description, "what was not ticked stays").toBe("");
  expect(img.attachments).toHaveLength(1);
  expect(img.parentId).toBe(env.homebox.garage);
  expect(env.homebox.tagCreates, "the new tag was not ticked, so it was not made").toBe(0);

  await drill.getByRole("button", { name: "Undo" }).click();
  await expect(drill.getByText("Undone.")).toBeVisible();
  expect(img.name).toBe("IMG_0412");
  expect(img.tagIds).toEqual([TOOLS_ID]);
  expect(img.parentId).toBe(env.homebox.garage);
  expect(puts(env)).toHaveLength(2);
});

test("a new tag is made only when it is ticked", async ({ page, env }) => {
  env.allowSaves();
  const { img } = await ready(page, env);
  await suggested(page);
  const drill = card(page, "IMG_0412");
  await expect(drill.getByText("new", { exact: true })).toBeVisible();
  await drill.getByLabel("Hardware").check();
  await drill.getByRole("button", { name: "Save ticked" }).click();
  await expect(drill.locator(".tidy-saved")).toContainText("Saved");
  expect(env.homebox.tagCreates).toBe(1);
  const made = env.homebox.tags.find((t) => t.name === "Hardware")!;
  expect(img.tagIds).toEqual([TOOLS_ID, made.id]);
  expect(img.name, "the name was not ticked").toBe("IMG_0412");
});

test("nothing written without a tick", async ({ page, env }) => {
  const { img } = await ready(page, env); // no allowSaves(): the teardown fails on any write
  await suggested(page);
  const drill = card(page, "IMG_0412");
  await page.getByRole("button", { name: "Tick all sure" }).click();
  await expect(drill.getByLabel("Description", { exact: true })).toBeChecked();
  await expect(drill.getByLabel("Fasteners")).toBeChecked();
  await expect(drill.getByLabel("Name", { exact: true })).not.toBeChecked(); // a replacement is never "sure"
  await expect(drill.getByLabel("Hardware")).not.toBeChecked(); // nor is a new tag
  await expect(page.getByRole("status", { name: "Ticked" })).toContainText("2 items with something ticked");
  await page.getByRole("link", { name: "Back to Tidy" }).click();
  await expect(page.getByRole("heading", { name: "Earlier" })).toBeVisible();
  expect(env.homebox.writes()).toEqual([]);
  expect(img.name).toBe("IMG_0412");
});

test("tick all sure, applied by the server, fills only empty fields", async ({ page, env }) => {
  env.allowSaves();
  const { img, hammer } = await ready(page, env);
  await suggested(page);
  const tid = page.url().split("/").pop();
  const r = await page.request.post(`${env.url}/api/v1/tidies/${tid}/approve-sure`);
  expect(r.status(), await r.text()).toBe(200);
  expect(img.name, "no replacement").toBe("IMG_0412");
  expect(img.description).toBe("Cordless drill, kept in the garage.");
  expect(img.tagIds).toEqual([TOOLS_ID, TAG_ID]);
  expect(hammer.description).toBe("Claw hammer, kept in the garage.");
  expect(env.homebox.tagCreates, "no new tag").toBe(0);
  expect(img.parentId, "no move").toBe(env.homebox.garage);
});

test("changed in Homebox", async ({ page, env }) => {
  const { img } = await ready(page, env);
  await suggested(page);
  const drill = card(page, "IMG_0412");
  await expect(drill.getByLabel("Name", { exact: true })).toBeEnabled();
  img.name = "Drill from the shop"; // somebody renames it in Homebox after the AI looked
  await page.reload();
  await expect(drill.getByLabel("Name", { exact: true })).toBeDisabled();
  await expect(drill.getByText("Changed in Homebox")).toBeVisible();
  await expect(drill.getByRole("button", { name: "Suggest again" })).toBeVisible();

  const tid = page.url().split("/").pop();
  const list = (await (await page.request.get(`${env.url}/api/v1/collections/${COLLECTION_HOME}/tidies`)).json()) as { id: string; items: { id: string; item_id: string; revision: number }[] }[];
  const row = list.find((t) => t.id === tid)!.items.find((i) => i.item_id === img.id)!;
  const direct = await page.request.post(`${env.url}/api/v1/tidies/${tid}/items/${row.id}/approve`, { data: { revision: row.revision, request_id: "direct-1", fields: ["name"], tags: [], place: false } });
  expect(direct.status(), await direct.text()).toBe(409);
  expect(env.homebox.writes()).toEqual([]);
});

test("an item with no place: undo says to move it back", async ({ page, env }) => {
  env.allowSaves();
  await quickStart(page, env);
  await useAi(page, env);
  const hb = env.homebox;
  hb.place("Shelf A", hb.garage);
  const drifting = hb.seed({ name: "IMG_0777", parentId: "" });
  await page.goto(`${env.url}/tidy`);
  await page.getByRole("button", { name: "Show items" }).click();
  await expect(page.getByRole("heading", { name: "Items to tidy" })).toBeVisible();
  await page.getByLabel("Suggest places").check();
  await page.getByRole("button", { name: "Suggest", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Suggestions" })).toBeVisible();
  const c = card(page, "IMG_0777");
  await expect(c.getByLabel("Place")).toBeEnabled();
  await c.getByLabel("Place").check();
  await c.getByRole("button", { name: "Save ticked" }).click();
  await expect(c.locator(".tidy-saved")).toContainText("place");
  expect(drifting.parentId).not.toBe("");
  await c.getByRole("button", { name: "Undo" }).click();
  await expect(c.getByText("Undone.")).toBeVisible();
  await expect(c.getByText("Everything else is back. Move it back in Homebox.")).toBeVisible();
});

test("tidy is private", async ({ page, env, browser }) => {
  await ready(page, env);
  await suggested(page);
  const tid = page.url().split("/").pop()!;
  const mine = (await (await page.request.get(`${env.url}/api/v1/collections/${COLLECTION_HOME}/tidies`)).json()) as { items: { id: string }[] }[];
  const iid = mine[0].items[0].id;
  const second = await browser.newContext({ reducedMotion: "reduce", viewport: { width: 1280, height: 800 } });
  try {
    const other = await second.newPage();
    await signInAs(other, env, "bea", HOMEBOX_TOKEN_HOME); // the same collection, another person
    const theirs = await other.request.get(`${env.url}/api/v1/collections/${COLLECTION_HOME}/tidies`);
    expect(theirs.status()).toBe(200);
    expect(await theirs.json()).toEqual([]);
    const urls = [`/api/v1/tidies/${tid}`, `/api/v1/tidies/${tid}/items/${iid}`];
    for (const u of urls) expect((await other.request.get(`${env.url}${u}`)).status(), u).toBe(404);
    const act = (path: string, data: unknown) => other.request.post(`${env.url}/api/v1/tidies/${tid}${path}`, { data });
    expect((await act(`/items/${iid}/approve`, { revision: 1, request_id: "x", fields: ["name"], tags: [], place: false })).status()).toBe(404);
    expect((await act(`/items/${iid}/undo`, { revision: 1, anyway: false })).status()).toBe(404);
    expect((await act(`/items/${iid}/dismiss`, { revision: 1 })).status()).toBe(404);
    expect((await act("/approve-sure", {})).status()).toBe(404);
  } finally {
    await second.close();
  }
});

test("paused and offline", async ({ page, env, context }) => {
  await ready(page, env);
  await priceAi(page, env, 10);
  await useAi(page, env, { monthly_limit_usd: 0.000001 });
  await page.reload();
  await suggest(page); // the limit is learned from the first refusal
  await expect(page.getByText(/AI limit is reached/).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Suggestions" })).toHaveCount(0);
  await page.getByRole("link", { name: "Back to Tidy" }).click();
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Suggest", exact: true })).toHaveAttribute("aria-disabled", "true");
  expect(env.ai.chats().filter((c) => c.text.includes("You tidy one item")), "a paused Tidy asks no AI").toHaveLength(0);

  await useAi(page, env, { monthly_limit_usd: null });
  await page.reload();
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Show items" })).not.toHaveAttribute("aria-disabled", "true");
  await context.setOffline(true);
  await expect(page.getByText("Tidy needs a connection.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Show items" })).toHaveAttribute("aria-disabled", "true");
  await expect(page.getByRole("button", { name: "Suggest", exact: true })).toHaveAttribute("aria-disabled", "true");
  await context.setOffline(false);
  await expect(page.getByText("Tidy needs a connection.")).toHaveCount(0);
});

// ---- screens -----------------------------------------------------------------------------------

async function snap(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur?.();
    window.scrollTo(0, 0);
  });
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect.soft(violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`), `axe on "${name}"`).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}

test("tidy screens", async ({ page, env, context }, info) => {
  env.allowSaves();
  const { img, hammer } = await ready(page, env);
  await snap(page, info, "tidy-empty");

  await page.getByRole("button", { name: "Show items" }).click();
  await expect(page.getByRole("heading", { name: "Items to tidy" })).toBeVisible();
  await snap(page, info, "tidy-picking");

  env.ai.setMode("hang"); // the AI is slow: the items wait
  await page.getByRole("button", { name: "Suggest", exact: true }).click();
  await expect(page.getByText("Looking at it…").first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Looking at your items" })).toBeVisible();
  await snap(page, info, "tidy-working");
  env.ai.setMode("answer");
  await expect(page.getByRole("heading", { name: "Suggestions" })).toBeVisible({ timeout: 30_000 });
  const drill = card(page, "IMG_0412");
  await expect(drill.getByLabel("Description", { exact: true })).toBeEnabled();
  await drill.getByLabel("Name", { exact: true }).check();
  await drill.getByLabel("Fasteners").check();
  await snap(page, info, "tidy-ready");

  hammer.description = "Claw hammer, 16 oz"; // changed in Homebox after the AI looked
  await page.reload();
  await expect(card(page, "Claw hammer").getByText("Changed in Homebox")).toBeVisible();
  await snap(page, info, "tidy-changed");

  await drill.getByLabel("Name", { exact: true }).check();
  await drill.getByLabel("Fasteners").check();
  await drill.getByRole("button", { name: "Save ticked" }).click();
  await expect(drill.locator(".tidy-saved")).toContainText("Saved");
  await snap(page, info, "tidy-saved");

  await drill.getByRole("button", { name: "Undo" }).click();
  await expect(drill.getByText("Undone.")).toBeVisible();
  expect(img.name).toBe("IMG_0412");
  await snap(page, info, "tidy-undone");

  await page.getByRole("link", { name: "Back to Tidy" }).click();
  await expect(page.getByRole("heading", { name: "Earlier" })).toBeVisible();
  await snap(page, info, "tidy-earlier");

  await priceAi(page, env, 10);
  await useAi(page, env, { monthly_limit_usd: 0.000001 });
  await page.reload();
  await suggest(page);
  await expect(page.getByText(/AI limit is reached/).first()).toBeVisible();
  await snap(page, info, "tidy-paused-run");
  await page.getByRole("link", { name: "Back to Tidy" }).click();
  await expect(page.getByRole("button", { name: "Suggest", exact: true })).toHaveAttribute("aria-disabled", "true");
  await snap(page, info, "tidy-paused");

  await useAi(page, env, { monthly_limit_usd: null });
  await page.reload();
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(0);
  await context.setOffline(true);
  await expect(page.getByText("Tidy needs a connection.")).toBeVisible();
  await snap(page, info, "tidy-offline");
  await context.setOffline(false);
});

// ---- the real Homebox --------------------------------------------------------------------------

const link = (hb: { url: string }, who: { key: string; collectionId: string }, path: string) =>
  fetch(`${hb.url}/api/v1${path}`, { redirect: "manual", headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId } });

async function upload(hb: { url: string }, who: { key: string; collectionId: string }, id: string, name: string, primary: boolean) {
  const form = new FormData();
  form.append("file", new Blob([new Uint8Array(largePicture())], { type: "image/jpeg" }), name);
  form.append("name", name);
  form.append("type", "photo");
  form.append("primary", String(primary));
  const r = await fetch(`${hb.url}/api/v1/entities/${id}/attachments`, { method: "POST", headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId }, body: form });
  expect(r.status, await r.text()).toBe(201);
}

test("Homebox tidy writes @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(240_000);
  env.allowSaves();
  const who = await hb.newPerson("Tidies");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const place = async (name: string, parentId?: string) => (await call("POST", "/entities", { name, parentId, entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const item = async (name: string, parentId: string) => (await call("POST", "/entities", { name, parentId, quantity: 1 })).json.id as string;
  const tag = async (name: string) => (await call("POST", "/tags", { name })).json.id as string;
  const garage = await place("Tidy garage");
  const shelf = await place("Shelf A", garage);
  const deep = await item("Item on the shelf", shelf);
  const rack = await item("IMG_0412", garage);
  const tools = await tag("Tools");
  const fasteners = await tag("Fasteners");

  // A place filter: repeated `parentIds`, matching only the place an item is directly in. The places inside are the caller's to list.
  const ids = async (query: string) => ((await call("GET", `/entities?${query}&page=1&pageSize=50`)).json.items as { id: string }[]).map((r) => r.id);
  const inGarage = await ids(`parentIds=${garage}`);
  expect(inGarage, "the item in the garage").toContain(rack);
  expect(inGarage, "an item on the shelf is not directly in the garage").not.toContain(deep);
  const both = await ids(`parentIds=${garage}&parentIds=${shelf}`);
  expect(both).toEqual(expect.arrayContaining([rack, deep]));
  expect(await ids(`parentIds=${shelf}`)).toEqual([deep]);

  // The item, with a photo, another tag and a custom field.
  await upload(hb, who, rack, "photo.jpg", true);
  const made = (await call("GET", `/entities/${rack}`)).json;
  const body: Record<string, unknown> = { ...made, parentId: made.parent.id, entityTypeId: made.entityType.id, tagIds: [tools], fields: [{ type: "text", name: "Colour", textValue: "red" }] };
  for (const k of ["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]) delete body[k];
  expect((await call("PUT", `/entities/${rack}`, body)).status).toBe(200);
  const before = (await call("GET", `/entities/${rack}`)).json;
  expect(before.fields.map((f: any) => [f.name, f.textValue])).toEqual([["Colour", "red"]]);
  const photo = before.attachments.find((a: any) => a.primary);

  // The primary photo downloads; a missing file is a 500 and a link a 302, and neither is a photo.
  const got = await link(hb, who, `/entities/${rack}/attachments/${photo.id}`);
  expect(got.status).toBe(200);
  expect(Buffer.from(await got.arrayBuffer()).subarray(0, 2).toString("hex")).toBe("ffd8");
  expect((await link(hb, who, `/entities/${rack}/attachments/00000000-0000-4000-8000-000000000000`)).status).toBe(500);
  const external = await call("POST", `/entities/${rack}/attachments/external`, { source_type: "link", external_id: "https://example.com/manual", title: "Manual", attachment_type: "manual" });
  expect(external.status, JSON.stringify(external.json)).toBe(201);
  const manual = (await call("GET", `/entities/${rack}`)).json.attachments.find((a: any) => a.title === "Manual");
  expect((await link(hb, who, `/entities/${rack}/attachments/${manual.id}`)).status).toBe(302);

  // Through whatsit: suggest with the photo and the places, tick the name, a tag, the new tag and the place.
  await quickStart(page, env, { url: hb.url, key: who.key });
  await useAi(page, env);
  await page.goto(`${env.url}/tidy`);
  await page.getByRole("button", { name: "Show items" }).click();
  await expect(page.getByRole("heading", { name: "Items to tidy" })).toBeVisible();
  await page.getByLabel("Look at photos too (costs more)").check();
  await page.getByLabel("Suggest places").check();
  await page.locator(".tidy-pick").filter({ hasText: "Item on the shelf" }).getByRole("checkbox").uncheck(); // only the drill
  await page.getByRole("button", { name: "Suggest", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Suggestions" })).toBeVisible({ timeout: 60_000 });
  expect(env.ai.chats().some((c) => c.text.includes("image_url")), "the photo was sent").toBe(true);
  expect((await call("GET", "/tags")).json.map((t: any) => t.name), "suggesting makes no tag").not.toContain("Hardware");
  const c = card(page, "IMG_0412");
  await expect(c.getByLabel("Description", { exact: true })).toBeEnabled();
  for (const label of ["Name", "Description"]) await c.getByLabel(label, { exact: true }).check();
  await c.getByLabel("Fasteners").check();
  await c.getByLabel("Hardware").check();
  await c.getByLabel("Place").check();
  await c.getByRole("button", { name: "Save ticked" }).click();
  await expect(c.locator(".tidy-saved")).toContainText("Saved", { timeout: 30_000 });

  const saved = (await call("GET", `/entities/${rack}`)).json;
  expect(saved.name).toBe("Cordless drill");
  expect(saved.description).toBe("Cordless drill, kept in the garage.");
  expect(saved.parent.id, "moved to the place").toBe(shelf);
  expect(saved.fields.map((f: any) => [f.name, f.textValue]), "custom fields kept").toEqual([["Colour", "red"]]);
  expect(saved.attachments.map((a: any) => a.title).sort(), "attachments kept").toEqual(["Manual", "photo.jpg"]);
  const names = saved.tags.map((t: any) => t.name).sort();
  expect(names, "other tags kept, ticked tags added").toEqual(["Fasteners", "Hardware", "Tools"]);
  const all = (await call("GET", "/tags")).json as { id: string; name: string }[];
  expect(all.filter((t) => t.name === "Hardware"), "the new tag is made once").toHaveLength(1);
  expect(all.find((t) => t.name === "Fasteners")!.id).toBe(fasteners);

  // Undo puts the fields, the tags and the place back.
  await c.getByRole("button", { name: "Undo" }).click();
  await expect(c.getByText("Undone.")).toBeVisible({ timeout: 30_000 });
  const undone = (await call("GET", `/entities/${rack}`)).json;
  expect([undone.name, undone.description, undone.parent.id]).toEqual(["IMG_0412", "", garage]);
  expect(undone.tags.map((t: any) => t.name)).toEqual(["Tools"]);
  expect(undone.fields.map((f: any) => [f.name, f.textValue])).toEqual([["Colour", "red"]]);
  expect(undone.attachments).toHaveLength(2);
});

test("tidy failed screen", async ({ page, env }, info) => {
  await ready(page, env);
  env.ai.setMode("notjson"); // the AI answers nonsense: each item fails at once
  await suggest(page);
  await expect(page.getByRole("heading", { name: "All done" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Couldn't be looked at.").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Suggest again" }).first()).toBeVisible();
  await snap(page, info, "tidy-failed");
});

// ---- the phone's nav with six items ------------------------------------------------------------

for (const width of [360, 390]) {
  test(`phone nav labels fit at ${width}px @phone`, async ({ page, env }, info) => {
    await ready(page, env);
    await suggested(page); // a ready item puts a count on the Tidy entry
    await page.setViewportSize({ width, height: 844 });
    await page.reload();
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: /Tidy\s*, \d+ ready/ })).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const shot = info.outputPath(`${info.project.name}-nav-${width}.png`);
    await nav.screenshot({ path: shot });
    await info.attach(`nav-${width}`, { path: shot, contentType: "image/png" });
    const cells = await nav.locator("a").evaluateAll((links) =>
      links.map((a) => {
        const r = a.getBoundingClientRect();
        const icon = a.querySelector("svg")!.getBoundingClientRect();
        return { name: a.textContent ?? "", left: r.left, right: r.right, iconTop: icon.top, fits: a.scrollWidth <= a.clientWidth + 1 };
      }),
    );
    expect(cells.length).toBe(6);
    for (const c of cells) expect(c.fits, `"${c.name}" fits its cell`).toBe(true);
    for (let i = 1; i < cells.length; i++) expect(cells[i].left, `"${cells[i].name}" does not overlap`).toBeGreaterThanOrEqual(cells[i - 1].right - 0.5);
    expect(Math.max(...cells.map((c) => c.right))).toBeLessThanOrEqual(width);
    const tops = cells.map((c) => Math.round(c.iconTop));
    expect(new Set(tops).size, `icons on one line (${tops.join(",")})`).toBe(1); // a badge must not push an icon up
  });
}
