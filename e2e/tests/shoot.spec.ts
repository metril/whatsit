import type { Page } from "@playwright/test";
import { COLLECTION_HOME, HOMEBOX_TOKEN_B } from "../stubs/homebox.ts";
import { picture } from "../stubs/pictures.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, seedSession, signInAs } from "./journey.ts";

const UUID = /\/shoot\/([0-9a-f-]{36})$/;
const DESKTOP = { width: 1280, height: 800 };

interface ServerPhoto {
  id: string;
  taken_at: string;
  state: string;
}
interface ServerSession {
  groups: { photos: ServerPhoto[] }[];
}

/** What the server holds for a session, as the signed-in person in `page` sees it. */
async function onServer(page: Page, env: Env, sid: string): Promise<ServerPhoto[][]> {
  const r = await page.request.get(`${env.url}/api/v1/sessions/${sid}`);
  if (!r.ok()) return [];
  return ((await r.json()) as ServerSession).groups.map((g) => g.photos);
}
const countOnServer = async (page: Page, env: Env, sid: string) => (await onServer(page, env, sid)).flat().length;

const shutter = (page: Page) => page.getByRole("button", { name: "Take photo" });
const done = (page: Page) => page.getByRole("button", { name: /^Done/ });

/** Opens the shoot screen, with the live camera in Chromium, and waits until the shutter works. */
async function openShoot(page: Page, env: Env, path = "/shoot"): Promise<string> {
  await page.goto(env.url + path);
  return readyToShoot(page);
}
async function readyToShoot(page: Page): Promise<string> {
  await expect(page).toHaveURL(UUID);
  const sid = UUID.exec(page.url())![1];
  if (page.context().browser()?.browserType().name() === "chromium") {
    const show = page.getByRole("button", { name: "Show camera here" });
    if (await show.isVisible()) await show.click();
    await expect(page.getByLabel("Camera")).toBeVisible();
  }
  await expect(shutter(page)).not.toHaveAttribute("aria-disabled", "true");
  return sid;
}

/** One photo as a new item, or as another photo of the last item, with whichever camera the browser has. */
async function take(page: Page, kind: "new" | "same" = "new"): Promise<void> {
  if (page.context().browser()?.browserType().name() === "chromium") {
    await (kind === "new" ? shutter(page) : page.getByRole("button", { name: "Same item" })).click();
    return;
  }
  throw new Error("this browser has no camera: add photos from the library");
}

/** Library photos, one item each: what a browser with no camera can do. */
async function addFromLibrary(page: Page, count: number, from = 0): Promise<void> {
  await page.getByTestId("library").setInputFiles(Array.from({ length: count }, (_, i) => ({ name: `shelf-${from + i}.jpg`, mimeType: "image/jpeg", buffer: picture(from + i) })));
}

/** The number a phone shows as "Done (n)" for what it took on this screen. */
const taken = (page: Page, n: number) => expect(done(page)).toHaveText(`Done (${n})`);

async function signedInPhone(page: Page, env: Env): Promise<void> {
  await quickStart(page, env);
}

test("shoot on the phone, see it on the desktop @phone", async ({ page, env, browser }) => {
  await signedInPhone(page, env);
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  const sid = await readyToShoot(page);
  await take(page);
  await take(page);
  await take(page, "same"); // item 2 has two photos
  await take(page);
  await take(page);
  await taken(page, 5);

  // A second signed-in browser, on a desktop, fills up while the phone shoots.
  const desk = await browser.newContext({ viewport: DESKTOP, reducedMotion: "reduce" });
  try {
    const sheet = await desk.newPage();
    await signInAs(sheet, env, "olive");
    await sheet.goto(`${env.url}/sessions/${sid}`);
    const frames = sheet.locator("[data-frame]");
    await expect(frames).toHaveCount(4);
    for (let i = 0; i < 10; i++) await take(page);
    await taken(page, 15);
    await expect(frames).toHaveCount(14); // arrived without reloading
    await expect(sheet.getByText("15 photos, 14 items")).toBeVisible();
    // Numbered in the order shot, and the extra photo is on the second item.
    await expect(frames.evaluateAll((all) => all.map((f) => f.getAttribute("data-frame")))).resolves.toEqual(Array.from({ length: 14 }, (_, i) => String(i + 1)));
    await expect(frames.nth(1)).toContainText("+1");
    await expect(frames.nth(0)).not.toContainText("+");
    await expect(sheet.locator(".sheet img")).toHaveCount(14);
    // The server's own order is the order of the shutter.
    const groups = await onServer(sheet, env, sid);
    expect(groups.map((g) => g.length)).toEqual([1, 2, ...Array(12).fill(1)]);
    const times = groups.flat().map((p) => p.taken_at);
    expect(times).toEqual([...times].sort());
  } finally {
    await desk.close();
  }

  // Done goes Home, which lists this shoot with its first photo.
  await done(page).click();
  await expect(page.getByRole("heading", { name: "Recent shoots" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Recent shoots" }).getByRole("link").first()).toContainText("15 photos");
  await expect(page.getByRole("list", { name: "Recent shoots" }).locator("img").first()).toBeVisible();
});

test("nothing is lost @phone", async ({ page, env, context }) => {
  test.setTimeout(180_000);
  await signedInPhone(page, env);
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  const sid = await readyToShoot(page);
  // The app's files are kept on the phone once the worker is running.
  await page.evaluate(async () => void (await navigator.serviceWorker.ready));
  await expect.poll(() => page.evaluate(async () => (await caches.keys()).length)).toBeGreaterThan(0);

  // No signal: five photos, then the page is closed, then opened again with still no signal.
  await context.setOffline(true);
  for (let i = 0; i < 5; i++) await take(page);
  await taken(page, 5);
  await expect(page.getByText(/5 photos waiting on this phone: no signal/)).toBeVisible();
  await page.close();
  const again = await context.newPage();
  await again.goto(`${env.url}/shoot/${sid}`);
  await expect(again.getByRole("button", { name: "Take photo" })).toBeVisible();
  await readyToShoot(again);
  await expect(again.getByText(/5 photos waiting on this phone/)).toBeVisible(); // still there, from before
  for (let i = 0; i < 2; i++) await take(again);
  await expect(again.getByText(/7 photos waiting on this phone/)).toBeVisible();

  // Back online: all seven arrive.
  await context.setOffline(false);
  await expect.poll(() => countOnServer(again, env, sid), { timeout: 60_000 }).toBe(7);
  await expect(again.getByText(/photos? waiting on this phone/)).toHaveCount(0);

  // The sign-in runs out: three more wait, and arrive after signing in again.
  await context.clearCookies();
  for (let i = 0; i < 3; i++) await take(again);
  await expect(again.getByText(/3 photos waiting on this phone/)).toBeVisible();
  await again.goto(`${env.url}/api/v1/auth/login?next=${encodeURIComponent(`/shoot/${sid}`)}`);
  await expect(again).toHaveURL(UUID);
  await expect.poll(() => countOnServer(again, env, sid), { timeout: 60_000 }).toBe(10);

  // The server restarts while photos are going up: every photo is there in the end, none twice.
  await readyToShoot(again);
  // Hold the uploads until the restart has begun, so that they really are in flight when the server goes.
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  await again.route(/\/api\/v1\/sessions\/[^/]+\/photos\//, async (route) => {
    await gate;
    await route.continue().catch(() => {});
  });
  for (let i = 0; i < 4; i++) await take(again);
  const restarting = env.restart();
  await again.waitForTimeout(500);
  release();
  await restarting;
  await again.unroute(/\/api\/v1\/sessions\/[^/]+\/photos\//);
  await expect.poll(() => countOnServer(again, env, sid), { timeout: 90_000 }).toBe(14);
  const ids = (await onServer(again, env, sid)).flat().map((p) => p.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(ids).toHaveLength(14);
});

test("Back and Done leave the shoot screen and keep every photo @both", async ({ page, env }) => {
  await signedInPhone(page, env);
  const chromium = page.context().browser()?.browserType().name() === "chromium";
  const shootAFew = async (n: number, from: number) => {
    if (chromium) for (let i = 0; i < n; i++) await take(page);
    else await addFromLibrary(page, n, from);
  };

  // Several bursts, then one Back: the shoot screen is gone and every photo is kept.
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  const sid = await readyToShoot(page);
  for (const burst of [0, 1, 2]) await shootAFew(4, burst * 4);
  await page.goBack();
  await expect(page).toHaveURL(`${env.url}/`);
  await expect(page.getByRole("link", { name: "Shoot", exact: true })).toBeVisible();
  await expect.poll(() => countOnServer(page, env, sid), { timeout: 60_000 }).toBe(12);

  // Done, then Back from Home, does not open the shoot screen again.
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  const second = await readyToShoot(page);
  await shootAFew(2, 20);
  await done(page).click();
  await expect(page).toHaveURL(`${env.url}/`);
  await page.goBack();
  await expect.poll(() => new URL(page.url()).pathname, { timeout: 3000 }).not.toMatch(/^\/shoot/);
  await page.waitForTimeout(500); // a late redirect back would show now
  expect(new URL(page.url()).pathname).not.toMatch(/^\/shoot/);
  await expect.poll(() => countOnServer(page, env, second), { timeout: 60_000 }).toBe(2);
});

test("the sheet has three or more columns from 900px, with the chosen item beside them @phone", async ({ page, env }) => {
  await signedInPhone(page, env);
  const seeded = await seedSession(page, env, [1, 2, 1, 1, 1, 1, 1, 1, 1, 1], { place: ["Garage"] });
  await page.goto(`${env.url}/sessions/${seeded.sid}`);
  const frames = page.locator("[data-frame]");
  await expect(frames).toHaveCount(10);
  const columns = () => frames.evaluateAll((all) => new Set(all.map((f) => (f as HTMLElement).offsetLeft)).size);
  for (const [width, least, side] of [[390, 2, false], [900, 3, true], [1100, 3, true], [1280, 3, true]] as const) {
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(columns, { message: `columns at ${width}px` }).toBeGreaterThanOrEqual(least);
    if (width === 390) expect(await columns()).toBe(2);
    await expect(page.getByRole("region", { name: "Item 1" })).toHaveCount(side ? 1 : 0);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `sideways scroll at ${width}px`).toBe(0);
  }
});

test("another collection stays private @phone", async ({ page, env, browser }) => {
  await signedInPhone(page, env);
  const mine = await seedSession(page, env, [1, 2]);
  const bea = await browser.newContext({ viewport: DESKTOP, reducedMotion: "reduce" });
  try {
    const other = await bea.newPage();
    await signInAs(other, env, "bea", HOMEBOX_TOKEN_B);
    const api = `${env.url}/api/v1`;
    // Her collection has nothing in it, and mine does not exist for her.
    expect((await other.request.get(`${api}/sessions/${mine.sid}`)).status()).toBe(404);
    expect((await other.request.get(`${api}/photos/${mine.photos[0]}/image?size=thumb`)).status()).toBe(404);
    expect((await other.request.get(`${api}/photos/${mine.photos[0]}/image?size=view`)).status()).toBe(404);
    expect((await other.request.get(`${api}/sessions?collection=${COLLECTION_HOME}`)).status()).toBe(404);
    expect((await other.request.delete(`${api}/photos/${mine.photos[0]}`)).status()).toBe(404);
    expect((await other.request.put(`${api}/sessions/${mine.sid}`, { data: { collection_id: COLLECTION_HOME } })).status()).toBe(404);
    await other.goto(`${env.url}/sessions/${mine.sid}`);
    await expect(other.getByText(/isn't here/)).toBeVisible();
    await other.goto(env.url);
    await expect(other.getByText("Nothing shot yet.")).toBeVisible();
    // Mine are still mine.
    expect(await onServer(page, env, mine.sid)).toHaveLength(2);
  } finally {
    await bea.close();
  }
});

test("test_no_homebox_write_without_approval @phone", async ({ page, env }) => {
  await signedInPhone(page, env);
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  const sid = await readyToShoot(page);
  for (let i = 0; i < 4; i++) await take(page, i === 2 ? "same" : "new");
  await taken(page, 4);
  await expect.poll(() => countOnServer(page, env, sid), { timeout: 60_000 }).toBe(4);
  await done(page).click();

  // Look at it, move an item, remove a photo and bring it back, finish and reopen.
  await page.getByRole("list", { name: "Recent shoots" }).getByRole("link").first().click();
  await expect(page.locator("[data-frame]")).toHaveCount(3);
  await page.locator("[data-frame]").first().click();
  await page.getByRole("button", { name: "Move to another place" }).click();
  await page.getByRole("treeitem", { name: /Garage/ }).click();
  await page.getByRole("button", { name: "Use this place" }).click();
  await expect(page.getByText("Garage", { exact: true })).toBeVisible();
  await page.locator("[data-frame]").nth(2).click(); // an item of one photo
  await page.getByRole("button", { name: "Remove photo" }).click();
  await expect(page.locator("[data-frame]")).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("[data-frame]")).toHaveCount(3);
  await page.getByRole("button", { name: "Finish" }).click();
  await page.getByRole("button", { name: "Reopen" }).click();
  await expect(page.getByRole("button", { name: "Finish" })).toBeVisible();

  // Not one write reached Homebox for any of it.
  expect(env.homebox.writes()).toEqual([]);
  expect(env.homebox.seen.length).toBeGreaterThan(0);

  // A new place is made only when "Create" is pressed, and that is the one write.
  await page.locator("[data-frame]").first().click();
  await page.getByRole("button", { name: "Move to another place" }).click();
  await page.getByRole("button", { name: "New place here" }).click();
  await page.getByLabel(/Name/).fill("Top shelf");
  expect(env.homebox.writes()).toEqual([]);
  await page.getByRole("button", { name: "Create" }).click();
  await expect.poll(() => env.homebox.writes().length).toBe(1);
  expect(env.homebox.writes()[0]).toMatchObject({ method: "POST", path: "/api/v1/entities", tenant: COLLECTION_HOME });
  expect(env.homebox.unapproved()).toEqual([]);
});

test("offline, reload, back online, with the library @webkit", async ({ page, env, context }) => {
  test.setTimeout(150_000);
  await signedInPhone(page, env);
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  await expect(page).toHaveURL(UUID);
  const sid = UUID.exec(page.url())![1];
  await expect(shutter(page)).not.toHaveAttribute("aria-disabled", "true");
  await page.evaluate(async () => void (await navigator.serviceWorker.ready));
  await expect.poll(() => page.evaluate(async () => (await caches.keys()).length)).toBeGreaterThan(0);

  await context.setOffline(true);
  await page.reload();
  await expect(page).toHaveURL(UUID);
  await expect(page.getByRole("button", { name: "Take photo" })).toBeVisible();
  await expect(shutter(page)).not.toHaveAttribute("aria-disabled", "true");
  await addFromLibrary(page, 3);
  await expect(page.getByText(/3 photos waiting on this phone: no signal/)).toBeVisible();

  await context.setOffline(false);
  await expect.poll(() => countOnServer(page, env, sid), { timeout: 60_000 }).toBe(3);
  await expect(page.getByText(/photos? waiting on this phone/)).toHaveCount(0);
});

