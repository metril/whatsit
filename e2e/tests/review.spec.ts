import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";
import { COLLECTION_HOME, HOMEBOX_TOKEN } from "../stubs/homebox.ts";
import { DESKTOP } from "./shooting.ts";

interface Row {
  id: string;
  group_id: string;
  name: string;
  state: string;
  revision: number;
  size: string;
  crop: number[] | null;
  photo_id: string | null;
  problem: string | null;
  quantity: number;
}

const drafts = async (page: Page, env: Env, sid: string) => ((await resultsOf(page, env, sid)) as unknown as { drafts: Row[] }).drafts;

/** A shelf of `n` photos, one item each, read by the stub AI, on a wide screen. Signed in with Homebox connected. */
async function shelf(page: Page, env: Env, n: number) {
  await quickStart(page, env);
  await useAi(page, env);
  env.ai.boxShare = [0.25, 0.25, 0.75, 0.75];
  await page.setViewportSize(DESKTOP);
  const shot = await seedSession(page, env, Array(n).fill(1), { place: ["Garage"], placeId: env.homebox.garage, large: true });
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.locator("[data-frame]")).toHaveCount(n);
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 60_000 }).toBe(n);
  return shot;
}

const frame = (page: Page, n: number) => page.locator(`[data-frame="${n}"]`);
/** The editor of the item on frame `n`, in the panel beside the sheet. */
async function open(page: Page, n: number) {
  await frame(page, n).click();
  const editor = page.locator(".sheet-side .draft-editor");
  await expect(editor).toHaveCount(1);
  return editor;
}
const fill = async (editor: ReturnType<Page["locator"]>, label: string, value: string) => {
  const field = editor.getByLabel(label, { exact: true });
  await field.fill(value);
  await field.blur();
};

test("review and save a shelf @phone", async ({ page, env }) => {
  env.allowSaves();
  const shot = await shelf(page, env, 6);
  const hb = env.homebox;

  // 1: rename and recount.
  let editor = await open(page, 1);
  await fill(editor, "Name", "Garden hose");
  await fill(editor, "How many", "2");
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].quantity).toBe(2);

  // 2: a screw, with its size typed.
  editor = await open(page, 2);
  await fill(editor, "Name", "Wood screws, countersunk");
  await fill(editor, "Size", "M3×12");

  // 3: another screw. Taking its size away brings the mark back and Approve is refused; one button gives it the size used before.
  editor = await open(page, 3);
  await fill(editor, "Name", "Machine screws");
  await fill(editor, "Size", "M3×8");
  await fill(editor, "Size", "");
  await expect(editor.getByText("Size needed")).toBeVisible();
  await editor.getByRole("button", { name: "Approve" }).click();
  await expect(editor.getByText("Needs a size. See Size above.")).toBeVisible();
  await editor.getByRole("group", { name: "Sizes used here" }).getByRole("button", { name: "M3×12" }).click();
  await expect(editor.getByLabel("Size", { exact: true })).toHaveValue("M3×12");
  await expect(editor.getByText("Size needed")).toHaveCount(0);

  // 4: the crop is moved with the arrow keys.
  const before = (await drafts(page, env, shot.sid))[3].crop;
  editor = await open(page, 4);
  await editor.getByRole("group", { name: /^Crop\./ }).focus();
  for (let i = 0; i < 3; i++) await page.keyboard.press("ArrowRight");
  await expect.poll(async () => (await drafts(page, env, shot.sid))[3].crop?.[0]).not.toBe(before?.[0]);

  // 5 is skipped; 1 to 4 and 6 are approved.
  editor = await open(page, 5);
  await editor.getByRole("button", { name: "Skip" }).click();
  await expect(editor.getByRole("button", { name: "Reopen" })).toBeVisible();
  for (const n of [1, 2, 3, 4, 6]) {
    editor = await open(page, n);
    await editor.getByRole("button", { name: "Approve" }).click();
    await expect(editor.getByRole("button", { name: "Reopen" })).toBeVisible();
  }
  expect(hb.writes()).toEqual([]); // nothing yet
  await page.getByRole("button", { name: "Save 5 to Homebox" }).click();
  await expect(page.getByText("5 saved to Homebox")).toBeVisible({ timeout: 45_000 });

  expect(hb.items).toHaveLength(5);
  const rows = await drafts(page, env, shot.sid);
  const skipped = rows[4];
  expect(skipped.state).toBe("skipped");
  const names = hb.items.map((i) => i.name);
  for (const wanted of ["Garden hose", "Machine screws, M3×12", "Wood screws, countersunk, M3×12"]) expect(names).toContain(wanted);
  expect(names.filter((n) => /^Widget \d+$/.test(n))).toHaveLength(2);
  for (const item of hb.items) {
    expect(item.parentId).toBe(hb.garage);
    expect(item.description).not.toContain("whatsit:");
    const titles = item.attachments.map((a) => a.title).sort();
    if (titles.length !== 2) await test.info().attach("attachments", { body: JSON.stringify(titles), contentType: "application/json" }); // issue #6 watch
    expect(titles).toHaveLength(2);
    expect(titles.filter((t) => t.endsWith("-crop.jpg"))).toHaveLength(1); // the crop once
    expect(item.attachments.find((a) => a.primary)?.title).toMatch(/-crop\.jpg$/);
  }
  const photoOfSkipped = skipped.photo_id as string;
  expect(hb.items.flatMap((i) => i.attachments.map((a) => a.title)).some((t) => t.startsWith(photoOfSkipped))).toBe(false); // none for the skipped one
  expect(hb.items.find((i) => i.quantity === 2)?.name).toBe("Garden hose");
});

/** Approves every draft that is ready, as pressing Approve would. */
async function approveAll(page: Page, env: Env, sid: string) {
  for (const d of await drafts(page, env, sid)) {
    if (d.state !== "ready") continue;
    const r = await page.request.post(`${env.url}/api/v1/drafts/${d.id}/approve`, { data: { revision: d.revision } });
    expect(r.status(), await r.text()).toBe(200);
  }
}

const states = async (page: Page, env: Env, sid: string) => (await drafts(page, env, sid)).map((d) => d.state);

test("the stub Homebox replaces a whole item on PUT, as the real one does @phone", async ({ env }) => {
  env.allowSaves();
  const base = `${env.homebox.url}/api/v1`;
  const headers = { authorization: `Bearer ${HOMEBOX_TOKEN}`, "x-tenant": COLLECTION_HOME, "content-type": "application/json" };
  const made = (await (await fetch(`${base}/entities`, { method: "POST", headers, body: JSON.stringify({ name: "Hammer", description: "Steel head.", quantity: 2, parentId: env.homebox.garage, manufacturer: "Acme" }) })).json()) as { id: string };
  const put = await fetch(`${base}/entities/${made.id}`, { method: "PUT", headers, body: JSON.stringify({ name: "Mallet", parentId: env.homebox.garage }) });
  expect(put.status).toBe(200);
  const item = env.homebox.items.find((i) => i.id === made.id)!;
  expect([item.name, item.description, item.manufacturer, item.quantity]).toEqual(["Mallet", "", "", 1]); // what the PUT left out is gone
});

test("nothing is written before approval and save @phone", async ({ page, env }) => {
  const shot = await shelf(page, env, 2);
  const editor = await open(page, 1);
  await fill(editor, "Name", "Garden hose");
  await editor.getByRole("group", { name: /^Crop\./ }).focus();
  await page.keyboard.press("ArrowDown");
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].name).toBe("Garden hose");
  await editor.getByRole("button", { name: "Approve" }).click();
  await expect(editor.getByRole("button", { name: "Reopen" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save 1 to Homebox" })).toBeVisible();
  await editor.getByRole("button", { name: "Reopen" }).click();
  await expect(editor.getByRole("button", { name: "Approve" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Save \d+ to Homebox/ })).toHaveCount(0);
  await page.reload();
  await expect(page.locator("[data-frame]")).toHaveCount(2);
  expect(env.homebox.writes()).toEqual([]);
  expect(env.homebox.items).toEqual([]);
  expect(env.homebox.seen.filter((s) => s.method !== "GET")).toEqual([]);
  // The fixture's own teardown checks it once more: saving was never allowed here.
});

test("Homebox down mid-save @phone", async ({ page, env }) => {
  env.allowSaves();
  const shot = await shelf(page, env, 3);
  await approveAll(page, env, shot.sid);
  await expect(page.getByRole("button", { name: "Save 3 to Homebox" })).toBeVisible();
  env.homebox.down = true;
  await page.getByRole("button", { name: "Save 3 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).map((d) => d.problem), { timeout: 30_000 }).toEqual(Array(3).fill("Can't reach Homebox. Trying again by itself."));
  expect(await states(page, env, shot.sid)).toEqual(Array(3).fill("saving")); // still saving, not failed
  expect(env.homebox.items).toEqual([]);
  env.homebox.down = false; // it comes back: the next try, by itself
  await expect(page.getByText("3 saved to Homebox")).toBeVisible({ timeout: 60_000 });
  expect(env.homebox.items).toHaveLength(3);
  expect(new Set(env.homebox.items.map((i) => i.name)).size).toBe(3);
  for (const item of env.homebox.items) expect(item.attachments).toHaveLength(2);
});

test("restart during save @phone", async ({ page, env }) => {
  env.allowSaves();
  const shot = await shelf(page, env, 3);
  await approveAll(page, env, shot.sid);
  const release = env.homebox.holdUploads();
  await page.getByRole("button", { name: "Save 3 to Homebox" }).click();
  await expect.poll(() => env.homebox.held(), { timeout: 30_000 }).toBeGreaterThan(0); // items are made; their pictures are on the way
  expect(env.homebox.items.length).toBeGreaterThan(0);
  await env.restart(release); // the pictures held up are never answered, and are sent again after the restart
  await expect.poll(async () => (await states(page, env, shot.sid)).every((s) => s === "saved"), { timeout: 60_000 }).toBe(true);
  expect(env.homebox.items).toHaveLength(3); // each once
  expect(new Set(env.homebox.items.map((i) => i.name)).size).toBe(3);
  for (const item of env.homebox.items) {
    const titles = item.attachments.map((a) => a.title);
    expect(new Set(titles).size).toBe(titles.length); // no picture twice
    expect(titles).toHaveLength(2);
  }
});

async function snap(page: Page, info: TestInfo, name: string, checked: string[]) {
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.());
  const { violations } = await new AxeBuilder({ page }).analyze();
  const summary = violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
  expect.soft(summary, `axe on "${name}"`).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
  checked.push(name);
}

test("review and save screens have no accessibility violations", async ({ page, env }, info) => {
  test.setTimeout(240_000);
  env.allowSaves();
  const hb = env.homebox;
  await quickStart(page, env);
  await useAi(page, env);
  env.ai.boxShare = [0.25, 0.25, 0.75, 0.75];
  const shot = await seedSession(page, env, [1, 1, 1, 1], { place: ["Garage"], placeId: hb.garage, large: true });
  const api = `${env.url}/api/v1`;
  // The fourth item's place is gone from Homebox, so it will not save.
  const gone = "00000000-0000-4000-8000-00000000dead";
  expect((await page.request.patch(`${api}/sessions/${shot.sid}/groups/${(await groupIds(page, env, shot.sid))[3]}`, { data: { place_id: gone, place_path: ["Old shelf"] } })).status()).toBeLessThan(300);
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.locator("[data-frame]")).toHaveCount(4);
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 60_000 }).toBe(4);
  const checked: string[] = [];

  const edit = async (n: number, body: object) => {
    const d = (await drafts(page, env, shot.sid))[n];
    const r = await page.request.patch(`${api}/drafts/${d.id}`, { data: { revision: d.revision, ...body } });
    expect(r.status(), await r.text()).toBe(200);
  };
  await edit(0, { name: "Wood screws", size: "M3×12" });
  await edit(1, { name: "Machine screws", size: "M3×8" });
  await edit(1, { size: "" }); // a fastener without a size: the mark and the buttons
  await page.reload();
  await expect(page.getByText("Size needed")).toBeVisible();
  await snap(page, info, "sheet-checks", checked);

  const dialog = page.getByRole("dialog");
  const openItem = async (n: number) => {
    if (await dialog.isVisible()) await page.keyboard.press("Escape");
    await frame(page, n).click();
    await expect(page.locator(".draft-editor")).toHaveCount(1);
  };
  const editor = page.locator(".draft-editor");

  await openItem(2);
  await expect(editor.getByRole("group", { name: "Sizes used here" })).toBeVisible();
  await snap(page, info, "editor-size-buttons", checked);
  await editor.getByRole("button", { name: "Approve" }).click();
  await expect(editor.getByText("Needs a size. See Size above.")).toBeVisible();
  await snap(page, info, "editor-size-refused", checked);
  await editor.getByRole("group", { name: "Sizes used here" }).getByRole("button", { name: "M3×12" }).click();
  await expect(editor.getByText("Size needed")).toHaveCount(0);

  await openItem(3);
  await editor.getByRole("group", { name: /^Crop\./ }).focus();
  for (let i = 0; i < 3; i++) await page.keyboard.press("ArrowRight");
  await expect.poll(async () => (await drafts(page, env, shot.sid))[2].crop?.[0]).toBeGreaterThan(0.22);
  await snap(page, info, "editor-crop", checked);

  await openItem(2);
  await editor.getByRole("button", { name: "Approve" }).click();
  await expect(editor.getByRole("button", { name: "Reopen" })).toBeVisible();
  await approveAll(page, env, shot.sid);
  if (await dialog.isVisible()) await page.keyboard.press("Escape"); // on a phone the editor covers the page
  await expect(page.getByRole("button", { name: "Save 4 to Homebox" })).toBeVisible();
  await snap(page, info, "approved", checked);

  const release = hb.holdUploads();
  try {
    await page.getByRole("button", { name: "Save 4 to Homebox" }).click();
    await expect.poll(() => hb.held(), { timeout: 30_000 }).toBeGreaterThan(0);
    await expect(page.getByText(/^Saving \d of \d…/)).toBeVisible();
    await snap(page, info, "saving", checked);
  } finally {
    release();
  }
  await expect.poll(async () => (await states(page, env, shot.sid)).sort(), { timeout: 60_000 }).toEqual(["save_failed", "saved", "saved", "saved"]);
  await expect(page.getByText("1 didn't save")).toBeVisible();
  await snap(page, info, "didnt-save", checked);
  await openItem(4);
  await expect(editor.getByText(/isn't in Homebox any more/)).toBeVisible();
  await snap(page, info, "editor-didnt-save", checked);
  await openItem(1);
  await expect(editor.getByRole("link", { name: "Open in Homebox" })).toBeVisible();
  await snap(page, info, "editor-saved", checked);

  await page.goto(`${env.url}/settings`);
  await expect(page.getByRole("region", { name: "Photos" })).toBeVisible();
  await snap(page, info, "settings-photos", checked);
  expect(checked).toHaveLength(10);
});

async function groupIds(page: Page, env: Env, sid: string): Promise<string[]> {
  const r = await page.request.get(`${env.url}/api/v1/sessions/${sid}`);
  return ((await r.json()) as { groups: { id: string }[] }).groups.map((g) => g.id);
}
