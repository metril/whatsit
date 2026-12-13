import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { eanPicture } from "../stubs/codes.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";
import { approveAndSave, homebox, readyToSave, rows as realRows } from "./real.ts";
import { DESKTOP, onServer } from "./shooting.ts";

const haveDocker = await dockerAvailable();
// Needs Docker for the app's image and the real Homebox. On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

interface Row {
  id: string;
  group_id: string;
  name: string;
  state: string;
  revision: number;
  sure: boolean;
  auto: boolean;
  can_undo: boolean;
  correcting: boolean;
  homebox_url: string | null;
}

const drafts = async (page: Page, env: Env, sid: string) => ((await resultsOf(page, env, sid)) as unknown as { drafts: Row[] }).drafts;

/** `n` photos, one item each, in a place of the home collection, read by the stub AI. `before` runs once the session exists and no photo has been sent. */
async function shelf(page: Page, env: Env, n: number, before?: (sid: string) => Promise<void>, wide = true) {
  await quickStart(page, env);
  await useAi(page, env);
  env.ai.boxShare = [0.25, 0.25, 0.75, 0.75];
  if (wide) await page.setViewportSize(DESKTOP);
  const shot = await seedSession(page, env, Array(n).fill(1), { place: ["Garage"], placeId: env.homebox.garage, large: true, ready: before });
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.locator("[data-frame]")).toHaveCount(n);
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 60_000 }).toBe(n);
  return shot;
}

const settled = (page: Page, env: Env, sid: string) =>
  expect.poll(async () => (await drafts(page, env, sid)).filter((d) => d.state === "ready" && !d.correcting).length, { timeout: 60_000 });

async function autoSaveOn(page: Page, env: Env, sid: string) {
  const r = await page.request.put(`${env.url}/api/v1/sessions/${sid}/auto-save`, { data: { on: true } });
  expect(r.status(), await r.text()).toBe(200);
}

test("correct, merge, split, retake @phone", async ({ page, env }) => {
  test.setTimeout(180_000);
  const hb = env.homebox;
  const shot = await shelf(page, env, 4);
  await settled(page, env, shot.sid).toBe(4);
  const frames = page.locator("[data-frame]");
  const editor = page.locator(".sheet-side .draft-editor");

  // Correct: the words go back with the photos and the answer replaces the item.
  await frames.nth(0).click();
  const before = (await drafts(page, env, shot.sid))[0];
  await editor.getByRole("button", { name: "Tell AI what's wrong" }).click();
  await editor.getByLabel("What's wrong?").fill("a brass hinge");
  await editor.getByRole("button", { name: "Send correction" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).map((d) => d.name), { timeout: 60_000 }).toContain("Corrected: a brass hinge");
  const words = env.ai.chats().map((c) => c.text).filter((t) => t.includes("a brass hinge"));
  expect(words.length).toBeGreaterThan(0); // the person's words went out with the photos
  expect((await drafts(page, env, shot.sid)).find((d) => d.id === before.id)).toMatchObject({ name: "Corrected: a brass hinge" }); // the answer replaced the item
  await settled(page, env, shot.sid).toBe(4);

  // Merge two items into the first one chosen.
  await page.getByRole("button", { name: "Select", exact: true }).click();
  await page.getByLabel("Select item 2").check();
  await page.getByLabel("Select item 3").check();
  await expect(page.getByText("Keeping")).toBeVisible();
  await page.getByRole("button", { name: "Merge 2" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 30_000 }).toBe(3);
  expect((await onServer(page, env, shot.sid)).map((g) => g.length).sort()).toEqual([1, 1, 2]);
  await expect(page.getByRole("button", { name: "Select", exact: true })).toBeVisible(); // choosing ends with the merge

  // Split one photo off the merged item.
  await expect(frames).toHaveCount(3);
  await frames.nth((await onServer(page, env, shot.sid)).findIndex((g) => g.length === 2)).click();
  await editor.getByRole("button", { name: "Split off one" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 30_000 }).toBe(4);
  expect((await onServer(page, env, shot.sid)).map((g) => g.length).sort()).toEqual([1, 1, 2]); // a split is a copy beside it: no photo moved or lost

  // Retake: the new photo stands in for the old one.
  const [first] = (await onServer(page, env, shot.sid))[0];
  await frames.nth(0).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Retake" }).click();
  await expect(page).toHaveURL(/\/shoot\/[0-9a-f-]{36}\?group=/);
  const show = page.getByRole("button", { name: "Show camera here" });
  await expect(page.getByLabel("Camera").or(show)).toBeVisible();
  if (await show.isVisible()) await show.click();
  await expect(page.getByLabel("Camera")).toBeVisible();
  const shutter = page.getByRole("button", { name: "Take photo" });
  await expect(shutter).not.toHaveAttribute("aria-disabled", "true");
  await shutter.click();
  await expect.poll(async () => (await onServer(page, env, shot.sid))[0].map((p) => p.id), { timeout: 30_000 }).not.toContain(first.id);
  expect((await onServer(page, env, shot.sid)).flat()).toHaveLength(4);
  expect(hb.writes()).toEqual([]); // none of it reached Homebox
});

test("auto-save saves only sure items, undo removes one @phone", async ({ page, env }) => {
  test.setTimeout(180_000);
  env.allowSaves();
  const hb = env.homebox;
  const [one, two] = [hb.seed({ name: "Widget 1", parentId: hb.garage }), hb.seed({ name: "Widget 2", parentId: hb.garage })]; // the same names as two the AI will find: not sure
  const shot = await shelf(page, env, 4, (sid) => autoSaveOn(page, env, sid));
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved").length, { timeout: 60_000 }).toBe(2);
  await settled(page, env, shot.sid).toBe(2);
  const saved = (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved");
  expect(saved.every((d) => d.auto && d.can_undo)).toBe(true);
  expect(saved.map((d) => d.name).sort()).toEqual(["Widget 3", "Widget 4"]);
  expect(hb.items.filter((i) => i.id !== one.id && i.id !== two.id).map((i) => i.name).sort()).toEqual(["Widget 3", "Widget 4"]);
  expect((await drafts(page, env, shot.sid)).filter((d) => d.state === "ready").map((d) => d.name).sort()).toEqual(["Widget 1", "Widget 2"]);

  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.getByRole("heading", { name: "Auto-saved (2)" })).toBeVisible();
  const undoneId = /\/item\/([0-9a-f-]{36})$/.exec((await drafts(page, env, shot.sid)).find((d) => d.name === "Widget 3")!.homebox_url ?? "")![1];
  await page.getByRole("button", { name: "Undo Widget 3" }).click();
  await expect(page.getByText("Widget 3 was taken back out of Homebox.")).toBeVisible();
  expect(hb.deleted).toEqual([undoneId]);
  expect(hb.items.map((i) => i.name).sort()).toEqual(["Widget 1", "Widget 2", "Widget 4"]);
  const back = (await drafts(page, env, shot.sid)).find((d) => d.name === "Widget 3")!;
  expect(back).toMatchObject({ state: "ready", auto: false });
  expect(hb.items.filter((i) => i.name === "Widget 3")).toHaveLength(0); // and it did not save itself again
  await expect(page.getByRole("heading", { name: "Auto-saved (1)" })).toBeVisible();
});

test("scan a bin label sets the place @phone", async ({ page, env }) => {
  const hb = env.homebox;
  await quickStart(page, env);
  await page.goto(`${env.url}/shoot`);
  await expect(page.getByRole("button", { name: "Scan bin" })).toBeVisible();
  await expect(page.locator(".shoot-place-name")).toHaveText("No place yet");
  await page.getByTestId("scan-camera").setInputFiles({ name: "label.jpg", mimeType: "image/jpeg", buffer: await env.qr(`${hb.url}/location/${hb.garage}`) });
  await expect(page.locator(".shoot-place-name")).toHaveText("Garage");
  // Not a Homebox label: said in words, and the place stays.
  await page.getByTestId("scan-camera").setInputFiles({ name: "label.jpg", mimeType: "image/jpeg", buffer: eanPicture() });
  await expect(page.getByText("That code isn't a Homebox label.")).toBeVisible();
  await expect(page.locator(".shoot-place-name")).toHaveText("Garage");
  // A link to somewhere else is no label either.
  await page.getByTestId("scan-camera").setInputFiles({ name: "label.jpg", mimeType: "image/jpeg", buffer: await env.qr("https://example.com/location/00000000-0000-4000-8000-000000000000") });
  await expect(page.getByText("That code isn't a Homebox label.")).toBeVisible();
  expect(hb.barcodes).toEqual([]); // a scan never asks a product database
});

async function snap(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.());
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect.soft(violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`), `axe on "${name}"`).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: !(await page.getByRole("dialog").count()) }); // a dialog is shown at the viewport, where its backdrop is
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}

test("correct, merge, auto-save, undo and scan screens have no accessibility violations", async ({ page, env }, info) => {
  test.setTimeout(240_000);
  env.allowSaves();
  const hb = env.homebox;
  hb.seed({ name: "Widget 1", parentId: hb.garage });
  hb.seed({ name: "Widget 2", parentId: hb.garage });
  const shot = await shelf(page, env, 4, (sid) => autoSaveOn(page, env, sid), false); // at the size of the project: phone or desktop
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved").length, { timeout: 60_000 }).toBe(2);
  await settled(page, env, shot.sid).toBe(2);
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.getByRole("heading", { name: "Auto-saved (2)" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "Auto-save" })).toHaveAttribute("aria-checked", "true");
  await snap(page, info, "auto-saved");

  // Off and on again: the switch asks first.
  await page.getByRole("switch", { name: "Auto-save" }).click();
  await expect(page.getByRole("switch", { name: "Auto-save" })).toHaveAttribute("aria-checked", "false");
  await page.getByRole("switch", { name: "Auto-save" }).click();
  await expect(page.getByRole("dialog", { name: "Turn on auto-save?" })).toBeVisible();
  await snap(page, info, "auto-save-dialog");
  await page.getByRole("button", { name: "Not now" }).click();

  // The box where a person says what is wrong.
  const waiting = (await drafts(page, env, shot.sid)).findIndex((d) => d.state === "ready");
  await page.locator("[data-frame]").nth(waiting).click();
  const editor = page.locator(".draft-editor"); // beside the sheet on a wide screen, in the viewer on a phone
  await editor.getByRole("button", { name: "Tell AI what's wrong" }).click();
  await editor.getByLabel("What's wrong?").fill("It is a brass hinge");
  await snap(page, info, "correct-box");
  await editor.getByRole("button", { name: "Cancel" }).click();
  if (await page.getByRole("dialog").isVisible()) await page.keyboard.press("Escape"); // the phone's viewer

  // Choosing items to merge.
  await page.getByRole("button", { name: "Select", exact: true }).click();
  const ready = (await drafts(page, env, shot.sid)).flatMap((d, i) => (d.state === "ready" ? [i + 1] : []));
  for (const n of ready) await page.getByLabel(`Select item ${n}`).check();
  await expect(page.getByText("Keeping")).toBeVisible();
  await snap(page, info, "merge-bar");
  await page.getByRole("button", { name: "Stop selecting" }).click();

  // Someone changed an auto-saved item in Homebox: undo says what and asks.
  const made = hb.items.find((i) => i.name === "Widget 3")!;
  made.name = "Widget 3, renamed";
  await page.getByRole("button", { name: "Undo Widget 3" }).click();
  await expect(page.getByRole("dialog", { name: "Changed in Homebox: Widget 3" })).toBeVisible();
  await snap(page, info, "undo-dialog");
  await page.getByRole("button", { name: "Keep it" }).click();
  expect(hb.deleted).toEqual([]);

  // The shoot screen with a label that is not Homebox's.
  await page.goto(`${env.url}/shoot`);
  await page.getByTestId("scan-camera").setInputFiles({ name: "label.jpg", mimeType: "image/jpeg", buffer: eanPicture() });
  await expect(page.getByText("That code isn't a Homebox label.")).toBeVisible();
  await snap(page, info, "scan-error");
});

// -- the real Homebox 0.27.1 -------------------------------------------------------------------

test("delete an item @contract", async ({ page, env, realHomebox: hb }) => {
  test.setTimeout(240_000);
  env.allowSaves();
  const who = await hb.newPerson("Deleter");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const { shot } = await readyToSave(page, env, who, hb.url, 2);
  await approveAndSave(page, env, shot.sid);
  await expect.poll(async () => (await realRows(page, env, shot.sid)).map((d) => d.state), { timeout: 60_000 }).toEqual(["saved", "saved"]);
  const [plain, renamed] = await realRows(page, env, shot.sid);
  const idOf = (d: { homebox_url: string | null }) => /\/item\/([0-9a-f-]{36})$/.exec(d.homebox_url ?? "")![1];

  // Does Homebox add pictures of its own (thumbnails) to an item after it is saved? If it did, every undo would report "photos changed".
  const attachments = async (id: string) => ((await call("GET", `/entities/${id}`)).json.attachments as { id: string; title: string; type: string }[]);
  const first = await attachments(idOf(plain));
  await new Promise((r) => setTimeout(r, 5000)); // thumbnails, if any, are made in the background
  const later = await attachments(idOf(plain));
  test.info().annotations.push({ type: "attachments-after-save", description: JSON.stringify({ right_after: first.map((a) => [a.title, a.type]), five_seconds_later: later.map((a) => [a.title, a.type]) }) });
  expect(later.map((a) => [a.title, a.type])).toEqual(first.map((a) => [a.title, a.type]));
  expect(later).toHaveLength(2); // the crop and the whole photo: nothing added by Homebox

  const file = (id: string, a: string) => call("GET", `/entities/${id}/attachments/${a}`);
  for (const a of later) expect((await file(idOf(plain), a.id)).status, "a picture is there before the delete").toBe(200);

  // Undo with nobody having touched it: deleted, and no "changed" question.
  const gone = await page.request.post(`${env.url}/api/v1/drafts/${plain.id}/undo`, { data: { revision: plain.revision } });
  expect(gone.status(), await gone.text()).toBe(200);
  expect((await call("GET", `/entities/${idOf(plain)}`)).status).toBe(404); // the item
  const after = await Promise.all(later.map(async (a) => (await file(idOf(plain), a.id)).status));
  test.info().annotations.push({ type: "attachment-status-after-delete", description: JSON.stringify(after) });
  for (const status of after) expect(status).not.toBe(200); // and its pictures are gone (Homebox answers an error, not 404)
  expect((await realRows(page, env, shot.sid)).find((d) => d.id === plain.id)!.state).toBe("ready");

  // Renamed in Homebox after saving: undo says so, and deletes only when told to.
  const item = (await call("GET", `/entities/${idOf(renamed)}`)).json;
  const put = await call("PUT", `/entities/${item.id}`, { ...Object.fromEntries(Object.entries(item).filter(([k]) => !["createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId", "location", "parent", "entityType", "tags"].includes(k))), parentId: item.parent.id, entityTypeId: item.entityType.id, tagIds: [], name: "Renamed in Homebox" });
  expect(put.status, JSON.stringify(put.json)).toBe(200);
  const current = (await realRows(page, env, shot.sid)).find((d) => d.id === renamed.id)!;
  const asked = await page.request.post(`${env.url}/api/v1/drafts/${renamed.id}/undo`, { data: { revision: current.revision } });
  expect(asked.status()).toBe(409);
  const body = (await asked.json()) as { error: { code: string; changes: { field: string }[] } };
  expect(body.error.code).toBe("item_changed");
  expect(body.error.changes.map((c) => c.field)).toContain("name");
  expect((await call("GET", `/entities/${item.id}`)).status).toBe(200); // still there
  const anyway = await page.request.post(`${env.url}/api/v1/drafts/${renamed.id}/undo`, { data: { revision: current.revision, anyway: true } });
  expect(anyway.status(), await anyway.text()).toBe(200);
  expect((await call("GET", `/entities/${item.id}`)).status).toBe(404);
});

test("barcode lookup @contract", async ({ realHomebox: hb }) => {
  test.setTimeout(60_000);
  const who = hb.a;
  const ask = (query: string) =>
    fetch(`${hb.url}/api/v1/products/search-from-barcode${query}`, { headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId }, signal: AbortSignal.timeout(15_000) });
  // The name productEAN is what Homebox reads: without it, a validation error (not a crash).
  const without = await ask("");
  expect(without.status).toBeGreaterThanOrEqual(400);
  expect(without.status).toBeLessThan(500);
  // Homebox asks public product databases, so the answer needs the network. The 204 "no match" handling is proven in backend/tests/test_codes.py.
  let status: number;
  let text = "";
  try {
    const found = await ask("?productEAN=2000000000008");
    status = found.status;
    text = await found.text();
  } catch {
    status = 0; // no answer in time
  }
  test.info().annotations.push({ type: "barcode-lookup", description: JSON.stringify({ status, body: text.slice(0, 200) }) });
  test.skip(status === 0 || status >= 500, "Homebox's public product database could not be reached");
  expect([200, 204], `Homebox answered ${status}: ${text.slice(0, 200)}`).toContain(status); // accepted: not the 4xx that no parameter got
  if (status === 200) expect(Array.isArray(JSON.parse(text))).toBe(true);
  else expect(text).toBe("");
});

test("asset link @contract", async ({ realHomebox: hb }) => {
  test.setTimeout(60_000);
  const who = await hb.newPerson("Linker");
  const call = (method: string, path: string, body?: unknown) => homebox(hb, who, method, path, body);
  const types = (await call("GET", "/entity-types")).json as { id: string; isLocation: boolean }[];
  const made = (await call("POST", "/entities", { name: "Linked bin", entityTypeId: types.find((t) => t.isLocation)!.id })).json;
  const entity = (await call("GET", `/entities/${made.id}`)).json;
  const formatted = String(entity.assetId); // Homebox writes it as a label prints it: 000-001
  expect(formatted).toMatch(/^\d{3}-\d{3}$/);
  test.info().annotations.push({ type: "asset", description: JSON.stringify({ assetId: entity.assetId, formatted }) });
  const found = await call("GET", `/assets/${formatted}`);
  expect(found.status, JSON.stringify(found.json).slice(0, 300)).toBe(200);
  expect(found.json.items.map((i: { id: string }) => i.id)).toContain(made.id); // a location is found by its asset number
  // The web paths: Homebox serves its app on any path, so a 200 here shows nothing about them; they come from Homebox's own label maker (/a/{asset}, /location/{id}, /item/{id}), not from this check.
  expect((await fetch(`${hb.url}/a/${formatted}`)).status).toBe(200);
});
