import { readFileSync } from "node:fs";
import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { LABELMAKER_KEY } from "../stubs/labelmaker.ts";
import { dockerAvailable } from "../stubs/realHomebox.ts";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";
import { rows } from "./real.ts";

const haveDocker = await dockerAvailable();
// Needs Docker for the app's image (and, for @contract, the label maker). On a developer's machine without it the tests skip; in CI they must run.
test.skip(!haveDocker && !process.env.CI, "Docker is not available");

interface Row {
  state: string;
  correcting: boolean;
  checks: string[];
}
interface Label {
  id: string;
  name: string;
  state: string;
  kind: string | null;
  photo_id: string | null;
  warnings: string[];
  crop: [number, number, number, number] | null;
  picked: boolean;
  printed: { by: string } | null;
}
interface LabelsOut {
  labels: Label[];
  prints: { id: string; state: string; printed_ids: string[] }[];
}

const drafts = async (page: Page, env: Env, sid: string) => ((await resultsOf(page, env, sid)) as unknown as { drafts: Row[] }).drafts;
const labelsOf = async (page: Page, env: Env, sid: string) => {
  const r = await page.request.get(`${env.url}/api/v1/sessions/${sid}/labels`);
  expect(r.status(), await r.text()).toBe(200);
  return (await r.json()) as LabelsOut;
};

/** Settings as a person would fill them in: the label maker's address and key. The tape stays the default, 12 mm TZe. */
async function connectLabelMaker(page: Page, env: Env, url: string, over: Record<string, unknown> = {}) {
  const r = await page.request.put(`${env.url}/api/v1/settings`, { data: { labelmaker_url: url, labelmaker_key: LABELMAKER_KEY, ...over } });
  expect(r.status(), await r.text()).toBe(200);
}

/** `n` items read by the stub AI, approved and saved to the stub Homebox, with the label maker connected. Signed in as the admin. Saving designs the labels: `beforeSave` sets up what that meets. */
async function savedShelf(page: Page, env: Env, n: number, labelMakerUrl = env.labelmaker.url, settings: Record<string, unknown> = {}, beforeSave: () => void = () => {}) {
  env.allowSaves();
  await quickStart(page, env);
  await useAi(page, env);
  await connectLabelMaker(page, env, labelMakerUrl, settings);
  env.ai.boxShare = [0.25, 0.25, 0.75, 0.75];
  const shot = await seedSession(page, env, Array(n).fill(1), { place: ["Garage"], placeId: env.homebox.garage, large: true });
  await expect
    .poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "ready" && !d.correcting && !d.checks.includes("unchecked")).length, { timeout: 60_000 })
    .toBe(n);
  beforeSave();
  // Approved last-shot first, so the order things are approved and saved in is not the order they were shot in.
  for (const d of (await rows(page, env, shot.sid)).reverse()) {
    const r = await page.request.post(`${env.url}/api/v1/drafts/${d.id}/approve`, { data: { revision: d.revision } });
    expect(r.status(), await r.text()).toBe(200);
  }
  expect((await page.request.post(`${env.url}/api/v1/sessions/${shot.sid}/save`)).status()).toBe(202);
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved").length, { timeout: 60_000 }).toBe(n);
  return shot;
}

const designCalls = (env: Env) => env.ai.chats().filter((c) => c.text.includes("You design one small label"));
const cards = (page: Page) => page.locator(".label-card");
const picturesLoaded = (page: Page, n: number) =>
  expect
    .poll(() => page.locator(".label-card img").evaluateAll((all) => all.filter((i) => (i as HTMLImageElement).naturalWidth > 0).length), { timeout: 30_000 })
    .toBe(n);

/** The item shows through a clipped frame: the whole photo is scaled and shifted inside it, so only the crop is seen. */
async function expectCropped(page: Page, crop: [number, number, number, number]) {
  const frame = page.locator(".stick-slot .picture-crop");
  const img = frame.locator("img");
  await expect(img).toBeVisible();
  await expect.poll(() => img.evaluate((i) => (i as HTMLImageElement).naturalWidth > 0)).toBe(true);
  const [f, i, slot] = await Promise.all([frame.boundingBox(), img.boundingBox(), page.locator(".stick-slot").boundingBox()]);
  if (!f || !i || !slot) throw new Error("no geometry");
  const [x, y, w, h] = crop;
  const near = (got: number, want: number, what: string) => expect(Math.abs(got - want), `${what}: ${got} vs ${want}`).toBeLessThan(Math.max(0.03 * Math.abs(want), 0.02));
  near(i.width / f.width, 1 / w, "photo width over frame width");
  near(i.height / f.height, 1 / h, "photo height over frame height");
  near((f.x - i.x) / i.width, x, "left edge of the crop in the photo");
  near((f.y - i.y) / i.height, y, "top edge of the crop in the photo");
  expect(i.width, "the photo is bigger than the frame that clips it").toBeGreaterThan(f.width * 1.2);
  expect(await frame.evaluate((e) => getComputedStyle(e).overflow)).toBe("hidden");
  expect(f.x).toBeGreaterThanOrEqual(slot.x - 1);
  expect(f.y).toBeGreaterThanOrEqual(slot.y - 1);
  expect(f.x + f.width).toBeLessThanOrEqual(slot.x + slot.width + 1);
  expect(f.y + f.height).toBeLessThanOrEqual(slot.y + slot.height + 1);
}

async function snap(page: Page, info: TestInfo, name: string, axe = true, full = true) {
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur?.();
    window.scrollTo(0, 0);
  });
  if (!axe) return shoot(page, info, name, full);
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect.soft(violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`), `axe on "${name}"`).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
  await shoot(page, info, name, full);
}

async function shoot(page: Page, info: TestInfo, name: string, full = true) {
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: full });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}

test("save, design, adjust, print, stick @phone", async ({ page, env }) => {
  test.setTimeout(180_000);
  env.allowPrints();
  const shot = await savedShelf(page, env, 3);

  await page.goto(`${env.url}/sessions/${shot.sid}/labels`);
  await expect(cards(page)).toHaveCount(3);
  await picturesLoaded(page, 3);
  await expect(page.locator(".label-kind")).toHaveText(["ID tag", "ID tag", "ID tag"]); // Homebox gave each item an asset id
  expect(env.labelmaker.previews).toHaveLength(3);
  expect(designCalls(env)).toHaveLength(3);
  // The order shot, from the photos: the group each label's photo was shot in. The AI names things in reading order, which is not this.
  const { labels } = await labelsOf(page, env, shot.sid);
  const shotAt = (l: Label) => shot.groups.findIndex((g) => g.includes(l.photo_id ?? ""));
  const inShotOrder = [...labels].sort((a, b) => shotAt(a) - shotAt(b));
  expect(labels.map(shotAt), "every label's photo is in a shot group").toEqual([0, 1, 2]);
  expect(labels.map((l) => l.id)).toEqual(inShotOrder.map((l) => l.id));
  const names = inShotOrder.map((l) => l.name);

  // Adjust the first: its words go to the AI, and the design comes back without the ID.
  await cards(page).nth(0).getByRole("button", { name: "Adjust" }).click();
  await cards(page).nth(0).getByLabel("Tell AI how to change it").fill("drop the ID");
  await cards(page).nth(0).getByRole("button", { name: "Send" }).click();
  await expect(cards(page).nth(0).locator(".label-kind")).toHaveText("Name and QR");
  await expect(cards(page).nth(1).locator(".label-kind")).toHaveText("ID tag");
  expect(designCalls(env).at(-1)?.text).toContain("drop the ID");

  // Nothing has printed yet. Print sends the three in the order shot, with links code made.
  expect(env.labelmaker.prints).toEqual([]);
  await page.getByRole("button", { name: "Print 3 labels" }).click();
  await expect.poll(() => env.labelmaker.prints.length).toBe(1);
  const sent = env.labelmaker.printed()[0] as { type: string; params: Record<string, string> }[];
  expect(sent.map((d) => d.params.name)).toEqual(names);
  expect(sent.map((d) => d.type)).toEqual(["homebox_location", "homebox_asset", "homebox_asset"]);
  for (const d of sent) {
    const item = env.homebox.items.find((i) => i.name === d.params.name);
    expect(item, d.params.name).toBeTruthy();
    expect(d.params.qr_data).toBe(d.type === "homebox_asset" ? `${env.homebox.url}/a/${item!.assetId}` : `${env.homebox.url}/item/${item!.id}`);
  }
  expect(env.labelmaker.prints[0].authorization).toBe(`Bearer ${LABELMAKER_KEY}`);

  // The stick view walks the printed labels in the same order.
  const stick = page.getByRole("dialog", { name: names[0] });
  await expect(stick).toBeVisible();
  for (const [at, name] of names.entries()) {
    await expect(page.getByRole("dialog", { name })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(`Label ${at + 1} of 3`, { exact: true })).toBeVisible();
    if (at < names.length - 1) await page.getByRole("button", { name: "Next" }).click();
  }
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText(/^Printed by /)).toHaveCount(3);
  expect(env.labelmaker.prints).toHaveLength(1);
});

test("rejected design is retried once", async ({ page, env }) => {
  test.setTimeout(120_000);
  env.labelmaker.rejectPreviews(1, "The name is too long for this tape.");
  const shot = await savedShelf(page, env, 1);
  await page.goto(`${env.url}/sessions/${shot.sid}/labels`);
  await picturesLoaded(page, 1);
  await expect(cards(page).nth(0)).toHaveAttribute("data-state", "ready");
  expect(designCalls(env)).toHaveLength(2); // the second asks again, and is told why the first was turned down
  expect(designCalls(env)[1].text).toContain("The name is too long for this tape.");
  expect(env.labelmaker.previews).toHaveLength(2);
});

test("stick view crops the item on every browser @both", async ({ page, env, browser }, info) => {
  test.setTimeout(150_000);
  env.allowPrints();
  const shot = await savedShelf(page, env, 1);
  await page.goto(`${env.url}/sessions/${shot.sid}/labels`);
  await picturesLoaded(page, 1);
  const before = await labelsOf(page, env, shot.sid);
  const crop = before.labels[0].crop;
  expect(crop, "the item has a box").not.toBeNull();
  await page.getByRole("button", { name: "Print 1 label" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expectCropped(page, crop!);
  // Playwright's screenshots (and axe) add a style element, which the app's policy refuses in WebKit. The checks above ran under the policy; the picture is taken in a second window of the same session without it.
  const plain = await browser.newContext({ storageState: await page.context().storageState(), bypassCSP: true, viewport: page.viewportSize()!, colorScheme: info.project.use.colorScheme, reducedMotion: "reduce" });
  try {
    const again = await plain.newPage();
    await again.goto(`${env.url}/sessions/${shot.sid}/labels`);
    await again.getByRole("button", { name: "Stick them on" }).click();
    await expect(again.locator(".stick-slot .picture-crop img")).toBeVisible();
    await expect.poll(() => again.locator(".stick-slot img").evaluate((i) => (i as HTMLImageElement).naturalWidth > 0)).toBe(true);
    await snap(again, info, "stick-view-crop", true, false);
  } finally {
    await plain.close();
  }
});

test("label screens have no accessibility violations", async ({ page, env }, info) => {
  test.setTimeout(240_000);
  env.allowPrints();
  const shot = await savedShelf(page, env, 4, undefined, {}, () => {
    // The label maker warns that the QR code is small: each label is ready and carries a note.
    env.labelmaker.warnings = [{ code: "barcode_small_module", severity: "warning", message: "QR code module size 1px is below the recommended minimum of 2px", object_id: null }];
    env.ai.setMode("hang"); // designing: the AI has not answered yet
  });

  await page.goto(`${env.url}/sessions/${shot.sid}/labels`);
  await expect(page.getByText("Designing…")).toHaveCount(4, { timeout: 30_000 });
  await snap(page, info, "labels-designing");

  // Ready.
  env.ai.setMode("answer");
  await picturesLoaded(page, 4);
  await expect(page.getByText("Designing…")).toHaveCount(0);
  await expect(page.getByText("The QR code may be hard to scan on 12 mm tape.")).toHaveCount(4);
  await snap(page, info, "labels-ready");

  // The adjust box, with words in it.
  await cards(page).nth(1).getByRole("button", { name: "Adjust" }).click();
  await cards(page).nth(1).getByLabel("Tell AI how to change it").fill("drop the ID");
  await snap(page, info, "adjust-box");
  await cards(page).nth(1).getByRole("button", { name: "Cancel" }).click();

  // Failed: the AI answers nonsense to an adjustment.
  env.ai.setMode("notjson");
  await cards(page).nth(2).getByRole("button", { name: "Adjust" }).click();
  await cards(page).nth(2).getByLabel("Tell AI how to change it").fill("make it bold");
  await cards(page).nth(2).getByRole("button", { name: "Send" }).click();
  await expect(cards(page).nth(2)).toHaveAttribute("data-state", "failed", { timeout: 30_000 });
  await snap(page, info, "labels-failed");
  env.ai.setMode("answer");
  await cards(page).nth(2).getByRole("button", { name: "Try again" }).click();
  await expect(cards(page).nth(2)).toHaveAttribute("data-state", "ready", { timeout: 30_000 });

  // Print: the stick view opens on the first label.
  await page.getByRole("button", { name: "Print 4 labels" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByText("Label 1 of 4", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(".stick-slot img")).toBeVisible();
  await snap(page, info, "stick-view");
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText(/^Printed by /)).toHaveCount(4, { timeout: 30_000 });
  await snap(page, info, "labels-printed");

  // Pressing Print again asks first.
  await page.getByRole("button", { name: "Print 4 labels" }).click();
  await expect(page.getByRole("dialog", { name: "Print these again?" })).toBeVisible();
  await snap(page, info, "print-again");
  await page.getByRole("button", { name: "Cancel" }).click();
  expect(env.labelmaker.prints).toHaveLength(1);

  // The tape, in Settings.
  await page.goto(`${env.url}/settings`);
  await expect(page.getByLabel("Tape")).toBeVisible();
  await snap(page, info, "settings-tape");
});

// The real label maker, mock printer, no key: it checks the shapes whatsit relies on, not the key.
const golden = JSON.parse(readFileSync(new URL("../fixtures/label-definitions.json", import.meta.url), "utf8")) as Record<string, Record<string, any>>;

test("@contract label maker v1", async ({ realLabelMaker: lm }) => {
  const types = await lm.call("GET", "/label-types");
  expect(types.status).toBe(200);
  expect((types.json as { type: string }[]).map((t) => t.type)).toEqual(expect.arrayContaining(["homebox_asset", "homebox_location", "text"]));

  const tapes = await lm.call("GET", "/tapes");
  expect(tapes.status).toBe(200);
  expect(tapes.json).toEqual(expect.arrayContaining([expect.objectContaining({ nominal_mm: 12, family: "tze" })]));

  // What whatsit builds for each kind (the golden file, which a backend test keeps in step with the builder) previews without a warning.
  for (const [kind, definition] of Object.entries(golden)) {
    const r = await lm.call("POST", "/render/preview", { definition, scale: 2 });
    expect(r.status, `${kind}: ${JSON.stringify(r.json).slice(0, 300)}`).toBe(200);
    expect(Buffer.from(r.json.png_b64, "base64").subarray(1, 4).toString(), kind).toBe("PNG");
    for (const w of r.json.warnings as { message: unknown }[]) expect(typeof w.message, `${kind}: whatsit reads each warning's message`).toBe("string");
    const serious = (r.json.warnings as { code: string; severity: string }[]).filter((w) => w.severity === "warning").map((w) => w.code);
    // Found by this test: on 12 mm tape a QR code always gets 1 px modules, so the label maker warns it "may not scan reliably". Everything else is clean.
    expect(serious, kind).toEqual(kind === "text" ? [] : ["barcode_small_module"]);
    const bare = structuredClone(definition);
    if ("show_qr" in bare.params) {
      bare.params.show_qr = false;
      const without = await lm.call("POST", "/render/preview", { definition: bare, scale: 2 });
      expect((without.json.warnings as { severity: string }[]).filter((w) => w.severity === "warning"), `${kind} without the QR code`).toEqual([]);
    }
  }

  // A name too long for its type is turned down in the words whatsit reads.
  const long = structuredClone(golden.name_qr);
  long.params.name = "x".repeat(300);
  const refused = await lm.call("POST", "/render/preview", { definition: long, scale: 2 });
  expect(refused.status).toBe(422);
  expect(refused.json.error.code).toBe("invalid_design");
  expect(typeof refused.json.error.message).toBe("string"); // whatsit passes it on to the AI

  // A print finishes, and the job holds the labels in the order sent.
  // The mock printer reports a 24 mm cassette: a design for any other tape fails the job.
  const sent = [golden.text, golden.id_tag, golden.name_qr].map((d, n) => ({ ...d, tape: { width_mm: 24, family: "tze" }, params: { ...d.params, ...(d.params.name ? { name: `Label ${n}` } : { lines: [`Label ${n}`] }) } }));
  const printed = await lm.call("POST", "/print", { labels: sent });
  expect(printed.status, JSON.stringify(printed.json)).toBeLessThan(300);
  let job = await lm.call("GET", `/print/jobs/${printed.json.job_id}`);
  const seen = new Set<string>([job.json.status]);
  for (let i = 0; i < 100 && job.json.status !== "done" && job.json.status !== "failed"; i++) {
    await new Promise((r) => setTimeout(r, 200));
    job = await lm.call("GET", `/print/jobs/${printed.json.job_id}`);
    seen.add(job.json.status);
  }
  // The statuses whatsit's client knows (labelmaker_client.STATES); anything else it would call an odd answer.
  expect([...seen].filter((x) => !["queued", "printing", "done", "failed", "canceled"].includes(x))).toEqual([]);
  expect(job.json.status).toBe("done");
  const held = job.json.definition.labels as { type: string; params: { name?: string; lines?: string[] } }[];
  expect(held.map((l) => l.type)).toEqual(["text", "homebox_asset", "homebox_location"]);
  expect(held.map((l) => l.params.name ?? l.params.lines?.[0])).toEqual(["Label 0", "Label 1", "Label 2"]);
});

test("whatsit designs and prints through the real label maker @contract", async ({ page, env, realLabelMaker: lm }) => {
  test.setTimeout(150_000);
  env.allowPrints();
  // Designed on the default 12 mm tape: the label maker warns that a QR code is small, which whatsit keeps as a note on a ready label.
  const shot = await savedShelf(page, env, 2, lm.url);
  const made = await page.request.post(`${env.url}/api/v1/sessions/${shot.sid}/labels`);
  expect(made.status(), await made.text()).toBe(202);
  await expect.poll(async () => (await labelsOf(page, env, shot.sid)).labels.map((l) => l.state), { timeout: 60_000 }).toEqual(["ready", "ready"]);
  expect((await labelsOf(page, env, shot.sid)).labels.map((l) => l.warnings)).toEqual([["The QR code may be hard to scan on 12 mm tape."], ["The QR code may be hard to scan on 12 mm tape."]]);
  // The mock printer reports a 24 mm cassette, and the label maker refuses to print a design made for another tape: change the tape and fit the labels to it.
  const tape = await page.request.put(`${env.url}/api/v1/settings`, { data: { label_tape: { width_mm: 24, family: "tze" } } });
  expect(tape.status(), await tape.text()).toBe(200);
  expect((await page.request.post(`${env.url}/api/v1/sessions/${shot.sid}/labels`)).status()).toBe(202);
  await expect.poll(async () => (await labelsOf(page, env, shot.sid)).labels.map((l) => `${l.state} ${l.warnings.length}`), { timeout: 60_000 }).toEqual(["ready 0", "ready 0"]);
  const { labels } = await labelsOf(page, env, shot.sid);
  const png = await page.request.get(`${env.url}/api/v1/labels/${labels[0].id}/preview`);
  expect((await png.body()).subarray(1, 4).toString()).toBe("PNG"); // drawn by the real renderer
  const pressed = await page.request.post(`${env.url}/api/v1/sessions/${shot.sid}/prints`, { data: { request_id: "contract-print-1" } });
  expect(pressed.status(), await pressed.text()).toBe(202);
  const print = (await pressed.json()) as { id: string };
  const state = async () => ((await (await page.request.get(`${env.url}/api/v1/prints/${print.id}`)).json()) as { state: string; problem: string | null; printed_ids: string[] });
  await expect.poll(async () => (await state()).state, { timeout: 60_000 }).toBe("done");
  expect((await state()).printed_ids).toEqual(labels.map((l) => l.id));
});
