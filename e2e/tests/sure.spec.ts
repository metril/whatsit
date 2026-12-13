import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";
import { DESKTOP } from "./shooting.ts";

interface Row {
  id: string;
  name: string;
  state: string;
  revision: number;
  sure: boolean;
  quantity: number;
  checks: string[];
  duplicates: { kind: string; id: string; name: string }[];
  new_tags: string[];
  target_id: string | null;
  target_name: string | null;
  add_quantity: boolean;
  problem: string | null;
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
  // The duplicate check has looked at every draft before any of them is edited.
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.checks.includes("unchecked")).length, { timeout: 60_000 }).toBe(0);
  return shot;
}

/** Changes one draft as the editor does, always from its latest revision. */
async function edit(page: Page, env: Env, sid: string, n: number, body: object): Promise<void> {
  const d = (await drafts(page, env, sid))[n];
  const r = await page.request.patch(`${env.url}/api/v1/drafts/${d.id}`, { data: { revision: d.revision, ...body } });
  expect(r.status(), await r.text()).toBe(200);
}

const approve = async (page: Page, env: Env, d: Row) => {
  const r = await page.request.post(`${env.url}/api/v1/drafts/${d.id}/approve`, { data: { revision: d.revision } });
  expect(r.status(), await r.text()).toBe(200);
};

test("approve sure saves only the sure ones @phone", async ({ page, env }) => {
  env.allowSaves();
  const hb = env.homebox;
  hb.seed({ name: "Claw hammer", parentId: hb.garage });
  const shot = await shelf(page, env, 6);
  // 2: the same name as an item in Homebox. 3: the AI proposes a tag Homebox lacks. 4: a screw with no size.
  await edit(page, env, shot.sid, 1, { name: "Claw hammer" });
  await edit(page, env, shot.sid, 2, { new_tags: ["Garden"] });
  await edit(page, env, shot.sid, 3, { name: "Machine screws", size: "M3×8" });
  await edit(page, env, shot.sid, 3, { size: "" });
  await expect
    .poll(async () => {
      const rows = await drafts(page, env, shot.sid);
      return [rows.filter((d) => d.sure).length, rows[1].duplicates.map((m) => m.name), rows[2].new_tags, rows[3].checks.includes("size_needed")];
    }, { timeout: 60_000 })
    .toEqual([3, ["Claw hammer"], ["Garden"], true]);
  const rows = await drafts(page, env, shot.sid);
  const sure = rows.filter((d) => d.sure).map((d) => d.name);

  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.getByText("3 need a look")).toBeVisible();
  expect(hb.writes()).toEqual([]);
  await page.getByRole("button", { name: "Approve 3 sure" }).click();
  await expect(page.getByText("3 approved. 3 need a look.")).toBeVisible();
  expect((await drafts(page, env, shot.sid)).filter((d) => d.state === "approved").map((d) => d.name).sort()).toEqual([...sure].sort());
  expect(hb.writes()).toEqual([]); // approved is not saved

  await page.getByRole("button", { name: "Save 3 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved").length, { timeout: 45_000 }).toBe(3);
  expect(hb.items.filter((i) => i.name !== "Claw hammer").map((i) => i.name).sort()).toEqual([...sure].sort());
  await expect(page.getByText("3 saved to Homebox")).toBeVisible(); // the page has seen the batch end before the next approval
  expect(hb.tagCreates).toBe(0); // the one with a new tag was not sure, so it was not touched
  expect((await drafts(page, env, shot.sid)).map((d) => d.state).filter((s) => s === "ready")).toHaveLength(3);

  // The one with the new tag, approved by hand: the tag is made once.
  await approve(page, env, (await drafts(page, env, shot.sid))[2]);
  await expect.poll(async () => (await drafts(page, env, shot.sid))[2].state).toBe("approved");
  await page.getByRole("button", { name: "Save 1 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid))[2].state, { timeout: 45_000 }).toBe("saved");
  expect(hb.tagCreates).toBe(1);
  expect(hb.tags.map((t) => t.name)).toContain("Garden");
  const garden = hb.tags.find((t) => t.name === "Garden")!;
  const tagged = (await drafts(page, env, shot.sid))[2].name;
  const made = hb.items.find((i) => i.name === tagged)!;
  expect(made.tagIds).toEqual([garden.id]);
});

test("add photos to an existing item @phone", async ({ page, env }) => {
  env.allowSaves();
  const hb = env.homebox;
  const old = hb.seed({ name: "Claw hammer", parentId: hb.garage, quantity: 3, serialNumber: "SN-9", notes: "Steel head.", manufacturer: "Acme", modelNumber: "CH-1", attachments: [{ title: "old.jpg", primary: true }] });
  const shot = await shelf(page, env, 1);
  await edit(page, env, shot.sid, 0, { name: "Claw hammer", quantity: 2 });
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].duplicates.length, { timeout: 60_000 }).toBe(1);
  const before = { ...old, attachments: [...old.attachments] };

  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await page.locator('[data-frame="1"]').click();
  const editor = page.locator(".sheet-side .draft-editor");
  await editor.getByRole("button", { name: "Add photos to it" }).click();
  await editor.getByLabel("Add 2 to its quantity").check();
  await editor.getByRole("list", { name: "Items in Homebox" }).getByRole("button", { name: /Claw hammer/ }).click();
  await expect(editor.getByText("Adds photos to Claw hammer")).toBeVisible();
  expect((await drafts(page, env, shot.sid))[0]).toMatchObject({ target_id: old.id, target_name: "Claw hammer", add_quantity: true });
  expect(hb.writes()).toEqual([]); // aiming is not saving
  await editor.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByRole("button", { name: "Save 1 to Homebox" })).toBeVisible();
  await page.getByRole("button", { name: "Save 1 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].state, { timeout: 45_000 }).toBe("saved");

  expect(hb.items).toHaveLength(1); // no second item
  const item = hb.items[0];
  expect(item.quantity).toBe(5);
  expect(item.attachments).toHaveLength(3); // the old picture, the crop and the whole photo
  expect(item.attachments.find((a) => a.title === "old.jpg")?.primary).toBe(true);
  expect(item.attachments.filter((a) => a.primary)).toHaveLength(1);
  expect(item.puts).toBe(1); // the quantity, once
  expect({ name: item.name, description: item.description, parentId: item.parentId, serial: item.serialNumber, model: item.modelNumber, maker: item.manufacturer, notes: item.notes, tags: item.tagIds }).toEqual({
    name: before.name, description: before.description, parentId: before.parentId, serial: before.serialNumber, model: before.modelNumber, maker: before.manufacturer, notes: before.notes, tags: before.tagIds,
  });
});

test("the item search of the stub follows the query and the picker finds by serial @phone", async ({ page, env }) => {
  env.allowSaves();
  const hb = env.homebox;
  hb.seed({ name: "Claw hammer", parentId: hb.garage, serialNumber: "SN-777" });
  hb.seed({ name: "Garden hose", parentId: hb.garage });
  const shot = await shelf(page, env, 1);
  const found = async (q: string) => {
    const r = await page.request.get(`${env.url}/api/v1/sessions/${shot.sid}/items`, { params: { q } });
    expect(r.status(), await r.text()).toBe(200);
    return ((await r.json()) as { name: string }[]).map((i) => i.name);
  };
  expect(await found("hose")).toEqual(["Garden hose"]);
  expect(await found("SN-777")).toEqual(["Claw hammer"]);
  expect(await found("nothing like it")).toEqual([]);
});

async function snap(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.());
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect.soft(violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`), `axe on "${name}"`).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect.soft(overflow, `sideways scroll on "${name}"`).toBe(0);
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}

test("sure and existing item screens have no accessibility violations", async ({ page, env }, info) => {
  test.setTimeout(180_000);
  env.allowSaves();
  const hb = env.homebox;
  hb.seed({ name: "Claw hammer", parentId: hb.garage, quantity: 3 });
  const shot = await shelf(page, env, 3);
  await edit(page, env, shot.sid, 0, { name: "Claw hammer" });
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].duplicates.length, { timeout: 60_000 }).toBe(1);
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await page.getByRole("button", { name: "Approve 2 sure" }).click();
  await expect(page.getByText("2 approved. 1 needs a look.")).toBeVisible();
  await snap(page, info, "sure-approved");

  await page.getByRole("button", { name: "Save 2 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid)).filter((d) => d.state === "saved").length, { timeout: 45_000 }).toBe(2);
  await expect(page.getByText("2 saved to Homebox")).toBeVisible();
  await snap(page, info, "sure-saved");

  await page.locator('[data-frame="1"]').click();
  const editor = page.locator(".sheet-side .draft-editor");
  await editor.getByRole("button", { name: "Add photos to it" }).click();
  await editor.getByRole("list", { name: "Items in Homebox" }).getByRole("button", { name: /Claw hammer/ }).click();
  await editor.getByRole("button", { name: "Approve" }).click();
  await page.getByRole("button", { name: "Save 1 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].state, { timeout: 45_000 }).toBe("saved");
  await expect(page.getByText("1 saved to Homebox")).toBeVisible();
  await snap(page, info, "saved-to-existing");
});
