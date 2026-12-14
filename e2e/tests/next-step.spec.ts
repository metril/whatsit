import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";

interface Row {
  id: string;
  state: string;
  revision: number;
}
const drafts = async (page: Page, env: Env, sid: string) => ((await resultsOf(page, env, sid)) as unknown as { drafts: Row[] }).drafts;

/** One photo, read by the stub AI, with a tag Homebox lacks so it is not sure. Phone sized. */
async function unsure(page: Page, env: Env) {
  await quickStart(page, env);
  await useAi(page, env);
  const shot = await seedSession(page, env, [1], { place: ["Garage"], placeId: env.homebox.garage, large: true });
  await expect.poll(async () => (await drafts(page, env, shot.sid)).length, { timeout: 60_000 }).toBe(1);
  await expect.poll(async () => ((await resultsOf(page, env, shot.sid)).drafts as unknown as { checks: string[] }[])[0].checks.includes("unchecked"), { timeout: 60_000 }).toBe(false);
  const d = (await drafts(page, env, shot.sid))[0];
  const r = await page.request.patch(`${env.url}/api/v1/drafts/${d.id}`, { data: { revision: d.revision, new_tags: ["Garden"] } });
  expect(r.status(), await r.text()).toBe(200);
  return shot;
}

test("the next step is always shown: review, approve, save @phone", async ({ page, env }) => {
  env.allowSaves();
  const hb = env.homebox;
  const shot = await unsure(page, env);

  await page.goto(env.url);
  const recent = page.getByRole("list", { name: "Recent shoots" });
  await expect(recent).toContainText("1 to review");
  await recent.getByRole("link").first().click();
  await expect(page.getByText("1 to review", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Review", exact: true }).click();
  const viewer = page.getByRole("dialog");
  await viewer.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(viewer.getByText("Approved. Not saved yet.")).toBeVisible();
  expect(hb.writes()).toEqual([]); // approved is not saved

  await viewer.getByRole("button", { name: /^Close/ }).click();
  await page.getByRole("button", { name: "Save 1 to Homebox" }).click();
  await expect.poll(async () => (await drafts(page, env, shot.sid))[0].state, { timeout: 45_000 }).toBe("saved");
  await page.locator('[data-frame="1"]').click();
  await expect(page.getByRole("dialog").getByRole("link", { name: "Open in Homebox" })).toBeVisible();
});

test("a shoot can be deleted from its sheet @phone", async ({ page, env }) => {
  const shot = await unsure(page, env);
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await page.getByRole("button", { name: "Delete shoot" }).click();
  const box = page.getByRole("dialog", { name: "Delete this shoot?" });
  await expect(box).toContainText("1 not saved to Homebox.");
  await box.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.getByRole("link", { name: "Shoot", exact: true })).toBeVisible();
  await expect(page).toHaveURL(`${env.url}/`);
  await expect(page.locator(`a[href="/sessions/${shot.sid}"]`)).toHaveCount(0);
  expect(env.homebox.writes()).toEqual([]);
});

test("batch AI holds the reading until Finish @phone", async ({ page, env }) => {
  await quickStart(page, env);
  await useAi(page, env);
  const shot = await seedSession(page, env, [1], {
    place: ["Garage"],
    placeId: env.homebox.garage,
    large: true,
    ready: async (sid) => {
      const r = await page.request.put(`${env.url}/api/v1/sessions/${sid}/ai-mode`, { data: { mode: "batch" } });
      expect(r.status(), await r.text()).toBe(200);
    },
  });
  const state = async () => Object.values((await resultsOf(page, env, shot.sid)).groups)[0]?.state;
  await expect.poll(state, { timeout: 30_000 }).toBe("held");
  await page.goto(`${env.url}/sessions/${shot.sid}`);
  await expect(page.getByText("1 item waiting")).toBeVisible();
  await expect(page.getByRole("switch", { name: "Batch AI" })).toHaveAttribute("aria-checked", "true");
  expect((await resultsOf(page, env, shot.sid)).drafts).toEqual([]);

  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect.poll(async () => (await resultsOf(page, env, shot.sid)).drafts.length, { timeout: 60_000 }).toBe(1);
  await expect.poll(state, { timeout: 60_000 }).toBe("done");
  await expect(page.getByText("1 item waiting")).toHaveCount(0);
});
