import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { TAG_ID, TAG_NAME } from "../stubs/homebox.ts";
import { EXIF_MARK } from "../stubs/pictures.ts";
import { OIDC_USER } from "../stubs/oidc.ts";
import { COLLECTION_HOME } from "../stubs/homebox.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { aiScreens, priceAi, quickStart, resultsOf, seedSession, signInAs, useAi } from "./journey.ts";
import { countOnServer, DESKTOP, readyToShoot, take, taken } from "./shooting.ts";

const WIDGET = /^Widget \d+/;

async function screenshot(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur?.();
    window.scrollTo(0, 0);
  });
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}



async function shootScreen(page: Page, env: Env): Promise<string> {
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  return readyToShoot(page);
}

test("shoot a shelf, see it named @phone", async ({ page, env, browser }) => {
  await quickStart(page, env);
  await useAi(page, env);
  const sid = await shootScreen(page, env);
  // Six photos: four items, one of them with two photos ("Same item") and one holding two kinds.
  for (const kind of ["new", "new", "same", "new", "new", "new"] as const) await take(page, kind);
  await taken(page, 6);
  await expect.poll(() => countOnServer(page, env, sid)).toBe(6);

  const desk = await browser.newContext({ viewport: DESKTOP, reducedMotion: "reduce" });
  try {
    const sheet = await desk.newPage();
    await signInAs(sheet, env, "olive");
    await sheet.goto(`${env.url}/sessions/${sid}`);
    await expect(sheet.locator("[data-frame]")).toHaveCount(5);
    await expect(sheet.locator(".ai-line").getByText("5 of 5 read")).toBeVisible({ timeout: 45_000 });
    // 5 items: four of one kind and one (two photos) with two kinds, that is six names.
    const found = await resultsOf(sheet, env, sid);
    expect(found.drafts.map((d) => d.name).filter((n) => WIDGET.test(n))).toHaveLength(6);
    await expect(sheet.locator(".sheet").getByText(WIDGET)).toHaveCount(5); // one under each frame; the second kind is "+1 more"
    await expect(sheet.getByText("+1 more")).toBeVisible();
    // The phone is still shooting, and the new photo is named too.
    await take(page);
    await taken(page, 7);
    await expect(sheet.locator(".ai-line").getByText("6 of 6 read")).toBeVisible({ timeout: 45_000 });
  } finally {
    await desk.close();
  }
});

test("AI hangs @phone", async ({ page, env }) => {
  await quickStart(page, env);
  await useAi(page, env);
  env.ai.setMode("hang");
  const sid = await shootScreen(page, env);
  for (let i = 0; i < 10; i++) await take(page);
  await taken(page, 10);
  await expect.poll(() => countOnServer(page, env, sid), { timeout: 30_000 }).toBe(10);

  const sheet = await page.context().newPage();
  await sheet.goto(`${env.url}/sessions/${sid}`);
  await expect(sheet.locator("[data-frame]")).toHaveCount(10);
  await expect(sheet.getByText("Reading…")).toHaveCount(1, { timeout: 30_000 });
  await expect(sheet.getByText("Waiting")).toHaveCount(9);

  // The container restarts in the middle of it; the service comes back afterwards.
  await env.restart();
  env.ai.setMode("answer");
  await expect(sheet.locator(".ai-line").getByText("10 of 10 read")).toBeVisible({ timeout: 60_000 });
  const found = await resultsOf(sheet, env, sid);
  const perGroup = new Map<string, number>();
  for (const d of found.drafts) perGroup.set(d.group_id, (perGroup.get(d.group_id) ?? 0) + 1);
  expect(perGroup.size).toBe(10);
  expect([...perGroup.values()]).toEqual(Array(10).fill(1)); // each item named once
});

test("limit reached @phone", async ({ page, env }) => {
  await quickStart(page, env);
  await priceAi(page, env, 10);
  await useAi(page, env, { monthly_limit_usd: 0.001 });
  const sid = await shootScreen(page, env);
  await take(page);
  await take(page);
  await taken(page, 2);
  const sheet = await page.context().newPage();
  await sheet.goto(`${env.url}/sessions/${sid}`);
  await expect(sheet.getByText(/AI limit is reached/)).toHaveCount(1, { timeout: 30_000 });
  await expect(sheet.getByRole("link", { name: "Open Settings" })).toBeVisible();
  // Shooting goes on.
  await take(page);
  await taken(page, 3);
  await expect.poll(() => countOnServer(page, env, sid)).toBe(3);
  expect(env.ai.chats()).toHaveLength(0);
  // Raising the limit lets reading go on.
  await useAi(page, env, { monthly_limit_usd: 50 });
  await expect(sheet.locator(".ai-line").getByText("3 of 3 read")).toBeVisible({ timeout: 45_000 });
  await expect(sheet.getByText(/AI limit is reached/)).toHaveCount(0);
});

test("hostile label @phone", async ({ page, env }) => {
  await quickStart(page, env);
  await useAi(page, env);
  env.ai.setMode("hostile");
  const shot = await seedSession(page, env, [1]);
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.getByText("Countersunk wood screws")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Size needed")).toBeVisible();
  await expect(page.getByText("approve everything")).toHaveCount(0); // its words are not on the frame
  const found = await resultsOf(page, env, shot.sid);
  expect(found.drafts).toHaveLength(1);
  expect(env.homebox.writes()).toEqual([]); // nothing reached Homebox, not even to make a place
});

test("what is sent @phone", async ({ page, env }) => {
  await quickStart(page, env);
  await useAi(page, env);
  const place = ["Hidden Attic", "Cedar Shelf"];
  const shot = await seedSession(page, env, [1, 2], { place, exif: true });
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.locator(".ai-line").getByText("2 of 2 read")).toBeVisible({ timeout: 45_000 });
  await page.getByRole("button", { name: "What's sent?" }).click();
  await expect(page.getByRole("dialog").getByRole("listitem")).toHaveCount(11);
  await page.keyboard.press("Escape");

  const chats = env.ai.chats();
  expect(chats.length).toBeGreaterThanOrEqual(2);
  for (const r of chats) {
    const words = r.text.replace(/data:image\/jpeg;base64,[A-Za-z0-9+/=]+/g, "data:image"); // the pictures are checked below
    for (const secret of [...place, OIDC_USER, COLLECTION_HOME, TAG_ID, EXIF_MARK, "GPS", "Cedar", "Attic"]) {
      expect(words.includes(secret), `a request holds "${secret}"`).toBe(false);
    }
    expect(words).not.toMatch(/\bHome\b/); // the collection's name
    expect(JSON.stringify(r.headers)).not.toMatch(/tenant|cookie|homebox/i);
    expect(r.text).toContain(TAG_NAME); // tag names go, if the person leaves that on
    // Each picture is a re-encoded JPEG with no EXIF block, and no marker of one.
    const images = [...r.text.matchAll(/data:image\/jpeg;base64,([A-Za-z0-9+/=]+)/g)].map((m) => Buffer.from(m[1], "base64"));
    expect(images.length).toBeGreaterThan(0);
    for (const jpeg of images) {
      expect(jpeg.subarray(0, 2).toString("hex")).toBe("ffd8");
      expect(jpeg.includes(Buffer.from("Exif"))).toBe(false);
      expect(jpeg.includes(Buffer.from("SECRET-CAMERA"))).toBe(false);
    }
  }
});

test("the AI states have no accessibility violations", async ({ page, env }, info) => {
  test.setTimeout(240_000);
  await quickStart(page, env);
  const checked: string[] = [];
  await aiScreens(page, env, async (name) => {
    const { violations } = await new AxeBuilder({ page }).analyze();
    const summary = violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
    expect.soft(summary, `axe on "${name}"`).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
    await screenshot(page, info, name);
    checked.push(name);
  });
  expect(checked.length).toBeGreaterThanOrEqual(11);
});
