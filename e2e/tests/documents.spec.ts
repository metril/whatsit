import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { COLLECTION_HOME, HOMEBOX_TOKEN_HOME } from "../stubs/homebox.ts";
import type { StubItem } from "../stubs/homebox.ts";
import { PAPERLESS_TOKEN, PAPERLESS_TOKEN_B, PAPERLESS_ACCOUNT, TAG_RECEIPTS, TYPE_INVOICE } from "../stubs/paperless.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import { startRealPaperless } from "../stubs/realPaperless.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, signInAs, useAi } from "./journey.ts";
import { homebox } from "./real.ts";

const haveDocker = await dockerAvailable();
// Needs Docker for the app's image (and, for @contract, the real Paperless and Homebox). On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

const api = (env: Env) => `${env.url}/api/v1`;
const RECEIPT_TEXT = ["Acme Store", "Receipt 2026-03-04", "1 x Cordless drill 89.99", "2 x Garden hose 12.50", "1 x Gift wrap 3.00", "Warranty: 24 months"];

interface Summary {
  id: string;
  doc_id: number;
  title: string;
  state: string;
  matched: number;
  total: number;
}
interface Line {
  id: string;
  text: string;
  item: { id: string; name: string } | null;
  state: string;
  problem: string | null;
  proposals: { field: string; value: string; current: string | null; replace: boolean }[];
}
interface Full extends Summary {
  revision: number;
  lines: Line[];
  problem: string | null;
}

/** The address of Paperless saved as a server setting, and the person's token connected under Connections. */
async function connectPaperless(page: Page, env: Env, token = PAPERLESS_TOKEN) {
  const set = await page.request.put(`${api(env)}/settings`, { data: { paperless_url: env.paperless.url } });
  expect(set.status(), await set.text()).toBe(200);
  const r = await page.request.put(`${api(env)}/me/connections/paperless`, { data: { token } });
  expect(r.status(), await r.text()).toBe(200);
}

async function choose(page: Page, env: Env, collection: string, tags: number[] = [TAG_RECEIPTS.id], types: number[] = []) {
  const r = await page.request.put(`${api(env)}/documents/choices`, { data: { collection_id: collection, tag_ids: tags, type_ids: types } });
  expect(r.status(), await r.text()).toBe(200);
}

const receipts = async (page: Page, env: Env) => ((await (await page.request.get(`${api(env)}/documents`)).json()) as { receipts: Summary[] }).receipts;
const receipt = async (page: Page, env: Env, id: string) => (await (await page.request.get(`${api(env)}/documents/${id}`)).json()) as Full;

async function checkNow(page: Page, env: Env) {
  const r = await page.request.post(`${api(env)}/documents/check`);
  expect(r.status(), await r.text()).toBe(202);
}

/** Checks and waits until the document with this title is ready (or in `state`). */
async function readyReceipt(page: Page, env: Env, title: string, state = "ready"): Promise<Summary> {
  await checkNow(page, env);
  let found: Summary | undefined;
  await expect
    .poll(async () => (found = (await receipts(page, env)).find((r) => r.title === title))?.state, { timeout: 60_000, message: `${title} is ${state}` })
    .toBe(state);
  return found!;
}

/** A shop receipt in Paperless, and the Homebox items it names. */
function shopping(env: Env, over: { from?: string } = {}) {
  const hb = env.homebox;
  const where = { parentId: hb.garage, locationId: hb.garage };
  const drill = hb.seed({ name: "Cordless drill", ...where, purchaseFrom: over.from ?? "Old Shop" });
  const hose = hb.seed({ name: "Garden hose", ...where });
  const doc = env.paperless.add({ title: "Acme receipt", owner: PAPERLESS_ACCOUNT, content: RECEIPT_TEXT.join("\n"), created: "2026-03-04" });
  return { drill, hose, doc };
}

const links = (env: Env) => env.homebox.writes().filter((w) => w.kind === "link");
const puts = (env: Env) => env.homebox.writes().filter((w) => w.method === "PUT");

test("choose, check, match, approve", async ({ page, env }) => {
  test.setTimeout(120_000);
  await quickStart(page, env);
  await useAi(page, env);
  const { drill, hose, doc } = shopping(env);
  expect((await page.request.put(`${api(env)}/settings`, { data: { paperless_url: env.paperless.url } })).status()).toBe(200);

  // Connect Paperless as a person would, then choose the tag.
  await page.getByRole("link", { name: "Connections" }).first().click();
  await page.getByLabel("API token").fill(PAPERLESS_TOKEN);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  const form = page.getByRole("group", { name: "Documents to match" });
  await expect(form).toBeVisible();
  await form.getByLabel("Collection").selectOption({ label: "Home" });
  await form.getByLabel("Receipts").check();
  await form.getByRole("button", { name: "Save choices" }).click();
  await expect(form.getByText("Saved.")).toBeVisible();

  await page.getByRole("link", { name: "Documents" }).first().click();
  await expect(page.getByRole("heading", { name: "Documents", level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "Check now" }).click();
  const card = page.getByRole("list", { name: "Documents" }).getByRole("listitem");
  await expect(card).toContainText("2 of 3 lines matched", { timeout: 60_000 });
  await card.getByRole("link", { name: "Acme receipt" }).click();

  const lines = page.locator(".rlines > li");
  await expect(lines).toHaveCount(3);
  await expect(lines.nth(0)).toContainText("Cordless drill");
  await expect(lines.nth(0)).toContainText("Now: Old Shop");
  await expect(lines.nth(1)).toContainText("Garden hose");
  await expect(lines.nth(2)).toContainText("No item");
  // Looking is not writing: nothing has reached Homebox.
  expect(env.homebox.writes()).toEqual([]);

  env.allowSaves();
  await page.getByRole("button", { name: "Approve receipt" }).click();
  await expect(page.getByText("Saved to Homebox.")).toBeVisible({ timeout: 30_000 });

  const url = `${env.paperless.url}/documents/${doc.id}/details`;
  expect(links(env).map((l) => [l.path, l.body])).toEqual([
    [`/api/v1/entities/${drill.id}/attachments/external`, { source_type: "link", external_id: url, title: "Acme receipt", attachment_type: "receipt" }],
    [`/api/v1/entities/${hose.id}/attachments/external`, { source_type: "link", external_id: url, title: "Acme receipt", attachment_type: "receipt" }],
  ]);
  const sent = (id: string) => puts(env).find((p) => p.path === `/api/v1/entities/${id}`)!.body!;
  expect(puts(env)).toHaveLength(2);
  for (const id of [drill.id, hose.id]) expect(sent(id).locationId).toBe(env.homebox.garage); // a PUT replaces the item: where it is goes back too
  // The empty fields are filled; the drill's shop (purchaseFrom) was already set and is left alone.
  expect(sent(hose.id)).toMatchObject({ purchaseFrom: "Acme Store", purchaseDate: "2026-03-04", purchasePrice: 12.5, warrantyExpires: "2028-03-04" });
  expect(sent(drill.id)).toMatchObject({ purchaseFrom: "Old Shop", purchaseDate: "2026-03-04", purchasePrice: 89.99, warrantyExpires: "2028-03-04" });
  expect(drill.purchaseFrom).toBe("Old Shop");
  expect(env.homebox.items.find((i) => i.id === drill.id)?.attachments.map((a) => a.path)).toEqual([url]);
});

test("a filled field changes only when it is ticked", async ({ page, env }) => {
  test.setTimeout(120_000);
  await quickStart(page, env);
  await useAi(page, env);
  const { drill } = shopping(env);
  await connectPaperless(page, env);
  await choose(page, env, COLLECTION_HOME);
  const made = await readyReceipt(page, env, "Acme receipt");

  await page.goto(`${env.url}/documents/${made.id}`);
  const first = page.locator(".rlines > li").first();
  await expect(first).toContainText("Now: Old Shop");
  await first.getByLabel("Replace purchase from").click(); // it is checked once the server has taken the change
  await expect(first.getByLabel("Replace purchase from")).toBeChecked();
  env.allowSaves();
  await page.getByRole("button", { name: "Approve receipt" }).click();
  await expect(page.getByText("Saved to Homebox.")).toBeVisible({ timeout: 30_000 });
  const body = puts(env).find((p) => p.path === `/api/v1/entities/${drill.id}`)!.body!;
  expect(body.purchaseFrom).toBe("Acme Store");
});

test("matches are private", async ({ page, env, browser }) => {
  test.setTimeout(120_000);
  await quickStart(page, env);
  await useAi(page, env);
  shopping(env);
  env.paperless.add({ title: "Petra invoice", owner: "petra", content: ["Other Shop", "1 x Rake 7.00"].join("\n") });
  await connectPaperless(page, env);
  await choose(page, env, COLLECTION_HOME);
  const mine = await readyReceipt(page, env, "Acme receipt");

  const second = await browser.newContext({ reducedMotion: "reduce", viewport: { width: 1280, height: 800 } });
  try {
    const other = await second.newPage();
    await signInAs(other, env, "bea", HOMEBOX_TOKEN_HOME);
    const r = await other.request.put(`${api(env)}/me/connections/paperless`, { data: { token: PAPERLESS_TOKEN_B } });
    expect(r.status(), await r.text()).toBe(200);
    await choose(other, env, COLLECTION_HOME); // the same collection as the first person: receipts are private to the person, not the collection
    await checkNow(other, env);
    await expect.poll(async () => (await receipts(other, env)).map((x) => x.title), { timeout: 60_000 }).toEqual(["Petra invoice"]);
    expect((await other.request.get(`${api(env)}/documents/${mine.id}`)).status()).toBe(404);
    expect((await other.request.get(`${api(env)}/documents/${mine.id}/thumb`)).status()).toBe(404);
    expect((await other.request.post(`${api(env)}/documents/${mine.id}/dismiss`, { data: { revision: 1 } })).status()).toBe(404);
    await other.goto(`${env.url}/documents/${mine.id}`);
    await expect(other.getByText("This document isn't here any more.")).toBeVisible();
    // The first person still has her own, and it was never shown to the second.
    expect((await receipts(page, env)).map((x) => x.title)).toEqual(["Acme receipt"]);
    expect(env.paperless.seen.filter((s) => s.account === "petra" && s.path.startsWith(`/api/documents/${mine.doc_id}/`))).toEqual([]);
  } finally {
    await second.close();
  }
});

test("matching is off until tags are chosen", async ({ page, env }) => {
  await quickStart(page, env);
  await useAi(page, env);
  shopping(env);
  await connectPaperless(page, env);
  // The person can see what is on, and the page says it is off.
  await page.getByRole("link", { name: "Documents" }).first().click();
  await expect(page.getByText("Matching is off until you choose Paperless tags or types.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Check now" })).toHaveCount(0);
  const asked = await page.request.post(`${api(env)}/documents/check`);
  expect(asked.status()).toBe(409);
  // Give the checker a chance to (wrongly) look.
  await page.waitForTimeout(1500);
  expect(env.ai.requests).toEqual([]);
  expect(env.paperless.documentRequests()).toEqual([]);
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

const waitForThumbs = (page: Page) =>
  expect.poll(() => page.locator("img.doc-thumb").evaluateAll((all) => all.every((i) => (i as HTMLImageElement).naturalWidth > 0))).toBe(true);

test("documents, receipt and choices screens", async ({ page, env }, info) => {
  test.setTimeout(180_000);
  await quickStart(page, env);
  await useAi(page, env);
  const { drill, hose } = shopping(env);
  const rake = env.homebox.seed({ name: "Rake", parentId: env.homebox.garage });
  env.paperless.add({ title: "Hardware invoice", owner: PAPERLESS_ACCOUNT, content: ["Acme Store", "1 x Rake 9.99"].join("\n"), created: "2026-04-01", document_type: TYPE_INVOICE.id, tags: [] });
  await connectPaperless(page, env);

  // Off.
  await page.goto(`${env.url}/documents`);
  await expect(page.getByText("Matching is off until you choose Paperless tags or types.")).toBeVisible();
  await snap(page, info, "documents-off");

  // Choices.
  await page.goto(`${env.url}/connections`);
  const form = page.getByRole("group", { name: "Documents to match" });
  await form.getByLabel("Collection").selectOption({ label: "Home" });
  await form.getByLabel("Receipts").check();
  await form.getByLabel("Invoice").check();
  await snap(page, info, "choices");
  await form.getByRole("button", { name: "Save choices" }).click();
  await expect(form.getByText("Saved.")).toBeVisible();

  // Empty: chosen, nothing checked yet.
  await page.goto(`${env.url}/documents`);
  await expect(page.getByText("Nothing to look at yet.")).toBeVisible();
  await snap(page, info, "documents-empty");

  // A list.
  await page.getByRole("button", { name: "Check now" }).click();
  const cards = page.getByRole("list", { name: "Documents" }).getByRole("listitem");
  await expect(cards).toHaveCount(2, { timeout: 60_000 });
  await expect(cards.filter({ hasText: "Matching" })).toHaveCount(0, { timeout: 60_000 });
  await expect(cards.filter({ hasText: "Waiting" })).toHaveCount(0, { timeout: 60_000 });
  await waitForThumbs(page);
  await snap(page, info, "documents-list");

  // Ready.
  const all = await receipts(page, env);
  const acme = all.find((r) => r.title === "Acme receipt")!;
  const hardware = all.find((r) => r.title === "Hardware invoice")!;
  await page.goto(`${env.url}/documents/${acme.id}`);
  await expect(page.getByRole("button", { name: "Approve receipt" })).toBeVisible();
  await waitForThumbs(page);
  await snap(page, info, "receipt-ready");

  env.allowSaves(); // from here the test approves
  // Saving: Homebox does not answer, so the save waits and says so.
  env.homebox.down = true;
  await page.getByRole("button", { name: "Approve receipt" }).click();
  await expect(page.getByText("Homebox couldn't be reached. Trying again by itself.")).toBeVisible({ timeout: 30_000 });
  await snap(page, info, "receipt-saving");
  env.homebox.down = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("Saved to Homebox.")).toBeVisible({ timeout: 30_000 });
  await waitForThumbs(page);
  await snap(page, info, "receipt-saved");
  expect(links(env)).toHaveLength(2); // the stall and the retry made each link once
  expect([drill, hose].every((i) => env.homebox.items.find((x) => x.id === i.id)?.attachments.length === 1)).toBe(true);

  // A line that fails: its item was deleted in Homebox after the match.
  env.homebox.items.splice(env.homebox.items.findIndex((i: StubItem) => i.id === rake.id), 1);
  await page.goto(`${env.url}/documents/${hardware.id}`);
  await page.getByRole("button", { name: "Approve receipt" }).click();
  await expect(page.getByText("This item is no longer in Homebox.").first()).toBeVisible({ timeout: 30_000 });
  await waitForThumbs(page);
  await snap(page, info, "receipt-failed");
});

// ---- the real servers --------------------------------------------------------------------------

test("Paperless 3.6.0 answers what matching assumes @contract", async () => {
  test.setTimeout(300_000);
  const pl = await startRealPaperless();
  try {
    const tag = await pl.make("tags", "Receipts");
    const kind = await pl.make("document_types", "Invoice");
    const shop = await pl.make("correspondents", "Acme Store");
    const lines = ["Acme Store", "Date: 2026-03-04", "1 x Cordless drill 89.99", "Warranty: 24 months"];
    const before = new Date(Date.now() - 60_000).toISOString();
    const tagged = await pl.upload(pl.a, "Tagged receipt", lines, { tags: [tag], correspondent: shop });
    const typed = await pl.upload(pl.a, "Typed invoice", ["Typed shop", "1 x Garden hose 12.50"], { type: kind });

    // The token names its person.
    const me = await pl.call("GET", "/api/ui_settings/", { token: pl.a.token });
    expect([me.status, me.json.user.username]).toEqual([200, "ann"]);
    expect((await pl.call("GET", "/api/ui_settings/", { token: "not-a-token" })).status).toBe(401);

    // A tagged and a typed document come back from the filters whatsit sends, and only after `modified__gt`.
    const ask = async (filter: string, since: string) => {
      const r = await pl.call("GET", `/api/documents/?${filter}&modified__gt=${encodeURIComponent(since)}&ordering=modified,id&fields=id,title,created,modified,correspondent&page=1&page_size=100`, { token: pl.a.token });
      expect(r.status, r.bytes.toString()).toBe(200);
      return r.json as { count: number; next: string | null; results: { id: number; title: string; created: string; modified: string; correspondent: number | null }[] };
    };
    const byTag = await ask(`tags__id__in=${tag}`, before);
    expect(byTag.results.map((d) => d.id)).toEqual([tagged]);
    expect(byTag.results[0]).toMatchObject({ title: "Tagged receipt", created: "2026-03-04", correspondent: shop });
    expect((await ask(`document_type__id__in=${kind}`, before)).results.map((d) => d.id)).toEqual([typed]);
    expect((await ask(`tags__id__in=${tag}`, byTag.results[0].modified)).results).toEqual([]);

    // The text, date and sender come from the document itself; the thumbnail is a picture.
    const one = (await pl.call("GET", `/api/documents/${tagged}/`, { token: pl.a.token })).json;
    expect(one.content).toContain("1 x Cordless drill 89.99");
    expect([one.created, one.correspondent, one.tags]).toEqual(["2026-03-04", shop, [tag]]);
    const names = await pl.call("GET", `/api/correspondents/?id__in=${shop}`, { token: pl.a.token });
    expect(names.json.results.map((c: { name: string }) => c.name)).toEqual(["Acme Store"]);
    const thumb = await pl.call("GET", `/api/documents/${tagged}/thumb/`, { token: pl.a.token });
    expect([thumb.status, thumb.headers.get("content-type")]).toEqual([200, expect.stringMatching(/^image\/(webp|png|jpeg)/)]);
    expect((await pl.call("GET", "/api/tags/", { token: pl.a.token })).json.results.map((t: { name: string }) => t.name)).toEqual(["Receipts"]);

    // A private document is not seen by anyone else, who is not a superuser either.
    const bob = await pl.call("GET", "/api/documents/", { token: pl.b.token });
    expect([bob.status, bob.json.count]).toEqual([200, 0]);
    expect((await ask(`tags__id__in=${tag}`, before)).count).toBe(1);
    expect((await pl.call("GET", `/api/documents/${tagged}/`, { token: pl.b.token })).status).toBe(404);
    expect([403, 404]).toContain((await pl.call("GET", `/api/documents/${tagged}/thumb/`, { token: pl.b.token })).status); // refused, never the picture
    const bobMe = (await pl.call("GET", "/api/ui_settings/", { token: pl.b.token })).json.user;
    expect([bobMe.username, bobMe.is_superuser]).toEqual(["bob", false]);

    // A smoke check only (the app answers HTML to any path): the page whatsit links to is a page of the Paperless UI, not an API route.
    const page = await pl.call("GET", `/documents/${tagged}/details`);
    expect([200, 302]).toContain(page.status);
    expect(page.headers.get("content-type")).toContain("text/html");
  } finally {
    await pl.stop();
  }
});

test("Homebox keeps a link attachment and shows empty purchase fields @contract", async ({ realHomebox: hb }) => {
  test.setTimeout(120_000);
  const who = await hb.newPerson("Links");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = (await call("POST", "/entities", { name: "Link shelf", entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const id = (await call("POST", "/entities", { name: "Linked item", parentId: shelf, quantity: 1 })).json.id as string;

  // An item nobody filled in: the empty values fill() and put_body treat as empty.
  const item = (await call("GET", `/entities/${id}`)).json;
  expect([item.purchaseFrom, item.purchasePrice, item.warrantyDetails, item.locationId]).toEqual(["", 0, "", undefined]);
  for (const f of ["purchaseTime", "purchaseDate", "warrantyExpires"]) if (f in item) expect(item[f] === "" || String(item[f]).startsWith("0001-01-01"), `${f}: ${item[f]}`).toBe(true);

  // The body attach_link sends.
  const url = "http://paperless.example.com/documents/7/details";
  const sent = await call("POST", `/entities/${id}/attachments/external`, { source_type: "link", external_id: url, title: "Acme receipt", attachment_type: "receipt" });
  expect(sent.status, JSON.stringify(sent.json)).toBeLessThan(300);
  const after = (await call("GET", `/entities/${id}`)).json;
  expect(after.attachments).toHaveLength(1);
  expect(after.attachments[0]).toMatchObject({ title: "Acme receipt", path: url, type: "receipt" });
});

test("approving on the real Homebox links once and fills what was empty @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Approver");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const shelf = (await call("POST", "/entities", { name: "Receipts shelf", entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const make = async (name: string) => (await call("POST", "/entities", { name, parentId: shelf, quantity: 1 })).json.id as string;
  const [drill, hose] = [await make("Cordless drill"), await make("Garden hose")];
  // The drill was bought from a shop already; PUT replaces the whole item, so read, then send everything.
  const current = (await call("GET", `/entities/${drill}`)).json;
  const body = { ...current, parentId: current.parent.id, entityTypeId: current.entityType.id, tagIds: [], purchaseFrom: "Old Shop" };
  for (const k of ["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]) delete body[k];
  expect((await call("PUT", `/entities/${drill}`, body)).status).toBe(200);

  await quickStart(page, env, { url: hb.url, key: who.key });
  await useAi(page, env);
  const doc = env.paperless.add({ title: "Acme receipt", owner: PAPERLESS_ACCOUNT, content: RECEIPT_TEXT.join("\n"), created: "2026-03-04" });
  await connectPaperless(page, env);
  await choose(page, env, who.collectionId);
  const made = await readyReceipt(page, env, "Acme receipt");
  expect(made.matched).toBe(2);

  const approve = async (requestId: string) => page.request.post(`${api(env)}/documents/${made.id}/approve`, { data: { revision: (await receipt(page, env, made.id)).revision, request_id: requestId } });
  const first = await approve("e2e-approve-0001");
  expect(first.status(), await first.text()).toBe(200);
  expect(((await first.json()) as Full).state).toBe("saved");
  const again = await approve("e2e-approve-0001"); // the same press again
  expect(again.status(), await again.text()).toBe(200);
  expect((await approve("e2e-approve-0002")).status()).toBe(409); // another press on a saved receipt

  const url = `${env.paperless.url}/documents/${doc.id}/details`;
  for (const id of [drill, hose]) {
    const item = (await call("GET", `/entities/${id}`)).json;
    expect(item.attachments.map((a: any) => [a.title, a.path])).toEqual([["Acme receipt", url]]);
    expect(item.purchasePrice).toBeGreaterThan(0);
    expect(String(item.purchaseDate ?? item.purchaseTime ?? "").slice(0, 10)).toBe("2026-03-04");
    expect(String(item.warrantyExpires).slice(0, 10)).toBe("2028-03-04");
    expect(item.parent.id).toBe(shelf);
  }
  expect((await call("GET", `/entities/${drill}`)).json.purchaseFrom).toBe("Old Shop"); // left alone
  expect((await call("GET", `/entities/${hose}`)).json.purchaseFrom).toBe("Acme Store"); // was empty
  // A retry of the whole receipt makes no second link either.
  const retried = await page.request.post(`${api(env)}/documents/${made.id}/retry`);
  expect(retried.status(), await retried.text()).toBe(409); // a saved receipt has nothing to try again
  expect(((await retried.json()) as { error: { code: string } }).error.code).toBe("not_changeable");
  expect((await call("GET", `/entities/${hose}`)).json.attachments).toHaveLength(1);
});

test("whatsit finds, reads and shows a document from the real Paperless @contract", async ({ page, env }) => {
  test.setTimeout(300_000);
  const pl = await startRealPaperless();
  try {
    await quickStart(page, env);
    await useAi(page, env);
    env.homebox.seed({ name: "Cordless drill", parentId: env.homebox.garage });
    const tag = await pl.make("tags", "Receipts");
    const shop = await pl.make("correspondents", "Acme Store");
    const id = await pl.upload(pl.a, "Acme receipt", ["Acme Store", "1 x Cordless drill 89.99", "1 x Gift wrap 3.00"], { tags: [tag], correspondent: shop });
    await pl.upload(pl.a, "Untagged note", ["1 x Garden hose 12.50"]);

    expect((await page.request.put(`${api(env)}/settings`, { data: { paperless_url: pl.url } })).status()).toBe(200);
    const r = await page.request.put(`${api(env)}/me/connections/paperless`, { data: { token: pl.a.token } });
    expect(r.status(), await r.text()).toBe(200); // a person who is not a superuser connects
    const offered = (await (await page.request.get(`${api(env)}/documents/choices`)).json()) as { tags: { id: number; name: string }[] };
    expect(offered.tags).toEqual([{ id: tag, name: "Receipts" }]);
    await choose(page, env, COLLECTION_HOME, [tag]);

    const made = await readyReceipt(page, env, "Acme receipt");
    expect([made.doc_id, made.matched, made.total]).toEqual([id, 1, 2]);
    expect((await receipts(page, env)).map((x) => x.title)).toEqual(["Acme receipt"]); // the untagged one is not looked at
    const full = await receipt(page, env, made.id);
    expect(full).toMatchObject({ sender: "Acme Store", link: `${pl.url}/documents/${id}/details` });
    const thumb = await page.request.get(`${api(env)}/documents/${made.id}/thumb`);
    expect([thumb.status(), thumb.headers()["content-type"]]).toEqual([200, expect.stringMatching(/^image\//)]);
    // The text Paperless read is what the AI was sent, and nothing from the untagged document was.
    const asked = env.ai.chats().map((c) => c.text).join("\n");
    expect(asked).toContain("Cordless drill");
    expect(asked).not.toContain("Garden hose");
  } finally {
    await pl.stop();
  }
});
