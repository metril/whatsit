import type { Page } from "@playwright/test";
import { picture } from "../stubs/pictures.ts";
import { expect } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";

export const UUID = /\/shoot\/([0-9a-f-]{36})$/;
export const DESKTOP = { width: 1280, height: 800 };

export interface ServerPhoto {
  id: string;
  taken_at: string;
  state: string;
}
export interface ServerSession {
  groups: { photos: ServerPhoto[] }[];
}

/** What the server holds for a session, as the signed-in person in `page` sees it. */
export async function onServer(page: Page, env: Env, sid: string): Promise<ServerPhoto[][]> {
  const r = await page.request.get(`${env.url}/api/v1/sessions/${sid}`);
  if (!r.ok()) return [];
  return ((await r.json()) as ServerSession).groups.map((g) => g.photos);
}
export const countOnServer = async (page: Page, env: Env, sid: string) => (await onServer(page, env, sid)).flat().length;

export const shutter = (page: Page) => page.getByRole("button", { name: "Take photo" });
export const done = (page: Page) => page.getByRole("button", { name: /^Done/ });

/** Opens the shoot screen, with the live camera in Chromium, and waits until the shutter works. */
export async function openShoot(page: Page, env: Env, path = "/shoot"): Promise<string> {
  await page.goto(env.url + path);
  return readyToShoot(page);
}
export async function readyToShoot(page: Page): Promise<string> {
  await expect(page).toHaveURL(UUID);
  const sid = UUID.exec(page.url())![1];
  if (page.context().browser()?.browserType().name() === "chromium") {
    const show = page.getByRole("button", { name: "Show camera here" });
    await expect(page.getByLabel("Camera").or(show)).toBeVisible();
    if (await show.isVisible()) await show.click();
    await expect(page.getByLabel("Camera")).toBeVisible();
  }
  await expect(shutter(page)).not.toHaveAttribute("aria-disabled", "true");
  return sid;
}

/** One photo as a new item, or as another photo of the last item, with whichever camera the browser has. */
export async function take(page: Page, kind: "new" | "same" = "new"): Promise<void> {
  if (page.context().browser()?.browserType().name() === "chromium") {
    await (kind === "new" ? shutter(page) : page.getByRole("button", { name: "Same item" })).click();
    return;
  }
  throw new Error("this browser has no camera: add photos from the library");
}

/** Library photos, one item each: what a browser with no camera can do. */
export async function addFromLibrary(page: Page, count: number, from = 0): Promise<void> {
  await page.getByTestId("library").setInputFiles(Array.from({ length: count }, (_, i) => ({ name: `shelf-${from + i}.jpg`, mimeType: "image/jpeg", buffer: picture(from + i) })));
}

/** The number a phone shows as "Done (n)" for what it took on this screen. */
export const taken = (page: Page, n: number) => expect(done(page)).toHaveText(`Done (${n})`);
