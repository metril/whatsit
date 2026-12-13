import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { COLLECTION_HOME, HOMEBOX_TOKEN_B } from "../stubs/homebox.ts";
import { subjectPicture } from "../stubs/pictures.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, signInAs, priceAi, useAi } from "./journey.ts";
import { homebox } from "./real.ts";

const haveDocker = await dockerAvailable();
// Needs Docker for the app's image (and, for @contract, the real Homebox). On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

// Each subject is drawn at its own width: the stub AI tells them apart by it.
const DRILL = 64;
const WRENCH = 66;
const TEAPOT = 68;
const BLANK = 70;
const photo = (width: number) => ({ name: "photo.png", mimeType: "image/png", buffer: subjectPicture(width) });

/** The stub AI, told what each subject looks like. */
function sees(env: Env) {
  env.ai.looks[DRILL] = { name: "Cordless drill", maker: "Acme", words: ["drill", "cordless"] };
  env.ai.looks[WRENCH] = { name: "Torque wrench", words: ["wrench"] };
  env.ai.looks[TEAPOT] = { name: "Teapot", words: ["teapot"] };
}

/** A home with a drill on Garage › Shelf A, an archived old drill, and a wrench inside the red toolbox on that shelf. */
function stocked(env: Env) {
  const hb = env.homebox;
  const shelf = hb.place("Shelf A", hb.garage);
  const drill = hb.seed({ name: "Cordless drill", parentId: shelf, description: "Drill driver, 18 V" });
  hb.seed({ name: "Old drill", parentId: shelf, archived: true });
  const toolbox = hb.seed({ name: "Red toolbox", parentId: shelf });
  const wrench = hb.seed({ name: "Torque wrench", parentId: toolbox.id });
  return { shelf, drill, toolbox, wrench };
}

async function ready(page: Page, env: Env) {
  await quickStart(page, env);
  await useAi(page, env);
  sees(env);
  const found = stocked(env);
  await page.goto(`${env.url}/find`);
  await expect(page.getByRole("heading", { name: "Find", level: 1 })).toBeVisible();
  return found;
}

const pick = (page: Page, width: number) => page.getByTestId("find-pick").setInputFiles(photo(width));
const writes = (env: Env) => env.homebox.seen.filter((s) => s.method !== "GET" && s.method !== "HEAD");

test("pick a photo, see where it is", async ({ page, env }) => {
  const { drill } = await ready(page, env);
  await pick(page, DRILL);
  const card = page.getByRole("list", { name: "Matches" }).getByRole("listitem");
  await expect(card).toHaveCount(1); // the archived old drill is not offered
  await expect(card).toContainText("Garage › Shelf A");
  await expect(card).toContainText("Cordless drill");
  await expect(card).toContainText("Likely");
  await expect(card.getByRole("link", { name: /Open in Homebox/ })).toHaveAttribute("href", `${env.homebox.url}/item/${drill.id}`);
  await expect(page.getByRole("heading", { name: "Where it is" })).toBeFocused();
  expect(env.ai.chats()).toHaveLength(2); // one look, one rank
  expect(env.homebox.seen.filter((s) => s.path.startsWith("/api/v1/entities")).length).toBeGreaterThan(0);
  expect(writes(env), "Find only reads").toEqual([]); // no allowSaves(): the teardown fails on any write too
});

test("nested and not found", async ({ page, env }) => {
  await ready(page, env);
  await pick(page, WRENCH);
  const card = page.getByRole("list", { name: "Matches" }).getByRole("listitem");
  await expect(card).toHaveCount(1);
  await expect(card).toContainText("Garage › Shelf A › Red toolbox");
  await expect(card).not.toContainText("Place unknown");

  await page.getByRole("button", { name: "Find another" }).click();
  await pick(page, TEAPOT);
  await expect(page.getByText("Not found in Home.")).toBeVisible();
  await expect(page.getByText("Looked for: Teapot")).toBeVisible();
  await expect(page.getByRole("list", { name: "Matches" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Not found" })).toBeFocused();
  expect(writes(env)).toEqual([]);
});

test("a photo of nothing says so", async ({ page, env }) => {
  await ready(page, env);
  await pick(page, BLANK);
  await expect(page.getByText("Couldn't tell what this is. Try a closer photo.")).toBeVisible();
  expect(env.ai.chats()).toHaveLength(1); // nothing to search for: no rank
  expect(env.homebox.seen.filter((s) => s.path === "/api/v1/entities")).toEqual([]);
});

test("paused and offline", async ({ page, env, context }) => {
  await ready(page, env);
  await priceAi(page, env, 10);
  await useAi(page, env, { monthly_limit_usd: 0.000001 });
  await page.reload();
  await pick(page, DRILL); // the limit is learned from the first refusal, which asks no AI
  await expect(page.getByText(/AI limit is reached/).first()).toBeVisible();
  await expect(page.getByRole("list", { name: "Matches" })).toHaveCount(0);
  await page.getByRole("button", { name: "Find another" }).click(); // Find's own refusal closed the gate
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Take photo" })).toHaveAttribute("aria-disabled", "true");
  await expect(page.getByRole("button", { name: "Pick a photo" })).toHaveAttribute("aria-disabled", "true");

  await useAi(page, env, { monthly_limit_usd: null });
  await page.reload();
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Take photo" })).not.toHaveAttribute("aria-disabled", "true");
  await context.setOffline(true);
  await expect(page.getByText("Find needs a connection.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Take photo" })).toHaveAttribute("aria-disabled", "true");
  await context.setOffline(false);
  await expect(page.getByText("Find needs a connection.")).toHaveCount(0);
  expect(env.ai.chats().filter((c) => c.text.includes("You look at one photo")), "a paused or offline Find asks no AI").toHaveLength(0);
});

test("find is private", async ({ page, env, browser }) => {
  await ready(page, env);
  const second = await browser.newContext({ reducedMotion: "reduce", viewport: { width: 1280, height: 800 } });
  try {
    const other = await second.newPage();
    await signInAs(other, env, "bea", HOMEBOX_TOKEN_B); // her own collection, not Home
    const r = await other.request.post(`${env.url}/api/v1/collections/${COLLECTION_HOME}/find`, { data: subjectPicture(DRILL), headers: { "content-type": "image/png" } });
    expect(r.status(), await r.text()).toBe(404);
    expect(env.ai.requests).toEqual([]);
  } finally {
    await second.close();
  }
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

test("find screens", async ({ page, env, context }, info) => {
  await ready(page, env);
  await snap(page, info, "find-empty");

  await pick(page, DRILL);
  await expect(page.getByRole("list", { name: "Matches" })).toBeVisible();
  await expect(page.locator("img.find-photo")).toBeVisible();
  await snap(page, info, "find-results");

  await page.getByRole("button", { name: "Find another" }).click();
  await pick(page, TEAPOT);
  await expect(page.getByText("Not found in Home.")).toBeVisible();
  await snap(page, info, "find-not-found");
  await page.getByRole("button", { name: "Find another" }).click();

  env.ai.setMode("hang");
  await pick(page, DRILL);
  await expect(page.getByText("Looking…")).toBeVisible();
  await snap(page, info, "find-finding");
  await page.getByRole("button", { name: "Cancel" }).click();

  env.ai.setMode("http500");
  await pick(page, DRILL);
  await expect(page.getByRole("heading", { name: "Find didn't work" })).toBeVisible();
  await snap(page, info, "find-failed");
  await page.getByRole("button", { name: "Find another" }).click();
  env.ai.setMode("answer");

  await context.setOffline(true);
  await expect(page.getByText("Find needs a connection.")).toBeVisible();
  await snap(page, info, "find-offline");
  await context.setOffline(false);

  await priceAi(page, env, 10);
  await useAi(page, env, { monthly_limit_usd: 0.000001 });
  await page.reload();
  await pick(page, DRILL); // Find's own refusal closes the gate
  await expect(page.getByText(/AI limit is reached/).first()).toBeVisible();
  await page.getByRole("button", { name: "Find another" }).click();
  await expect(page.getByText(/AI limit is reached/)).toHaveCount(1);
  await snap(page, info, "find-paused");
});

// ---- the real Homebox --------------------------------------------------------------------------

test("Homebox search and paths @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(180_000);
  const who = await hb.newPerson("Finds");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const place = async (name: string, parentId?: string) => (await call("POST", "/entities", { name, parentId, entityTypeId: types.find((t) => t.isLocation)!.id })).json.id as string;
  const item = async (name: string, parentId: string) => (await call("POST", "/entities", { name, parentId, quantity: 1 })).json.id as string;
  const garage = await place("Contract garage");
  const onShelf = await place("Contract shelf", garage);
  const gadget = await item("Plain gadget", onShelf);
  const toolbox = await item("Contract toolbox", onShelf);
  const wrench = await item("Contract wrench", toolbox);

  // Search reads maker, model and description, not only the name (partly, whatever the case).
  const current = (await call("GET", `/entities/${gadget}`)).json;
  const body: Record<string, unknown> = { ...current, parentId: current.parent.id, entityTypeId: current.entityType.id, tagIds: [], manufacturer: "Makerzz", modelNumber: "MODELQW42", description: "Whirring descword thing" };
  for (const k of ["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"]) delete body[k];
  expect((await call("PUT", `/entities/${gadget}`, body)).status).toBe(200);
  for (const term of ["makerzz", "MODELQW42", "descword"]) {
    const rows = (await call("GET", `/entities?q=${term}&page=1&pageSize=10&includeArchived=true`)).json.items as { id: string }[];
    expect(rows.map((r) => r.id), `a search for ${term} finds it`).toEqual([gadget]);
  }

  // An item in an item: `parent` is the outer item and `location` the place the outer one is in.
  const inner = (await call("GET", `/entities/${wrench}`)).json;
  expect([inner.parent.id, inner.parent.name, inner.location.id, inner.location.name]).toEqual([toolbox, "Contract toolbox", onShelf, "Contract shelf"]);
  const plain = (await call("GET", `/entities/${gadget}`)).json;
  expect([plain.parent.id, plain.location.id]).toEqual([onShelf, onShelf]);

  // Through whatsit: place_path gives the full way, never "Place unknown".
  await quickStart(page, env, { url: hb.url, key: who.key });
  await useAi(page, env);
  env.ai.looks[WRENCH] = { name: "Wrench", words: ["contract wrench"] };
  env.ai.looks[DRILL] = { name: "Gadget", words: ["plain gadget"] };
  await page.goto(`${env.url}/find`);
  await pick(page, WRENCH);
  const card = page.getByRole("list", { name: "Matches" }).getByRole("listitem");
  await expect(card).toContainText("Contract garage › Contract shelf › Contract toolbox", { timeout: 30_000 });
  await page.getByRole("button", { name: "Find another" }).click();
  await pick(page, DRILL);
  await expect(card).toContainText("Contract garage › Contract shelf", { timeout: 30_000 });
  await expect(card).not.toContainText("Contract toolbox");
  await expect(page.getByText("Place unknown")).toHaveCount(0);
});
