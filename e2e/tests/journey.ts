import { randomUUID } from "node:crypto";
import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";
import { COLLECTION_HOME, HOMEBOX_ACCOUNT, HOMEBOX_TOKEN } from "../stubs/homebox.ts";
import { OIDC_ADMIN_GROUP, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_USER } from "../stubs/oidc.ts";
import { PAPERLESS_ACCOUNT, PAPERLESS_TOKEN } from "../stubs/paperless.ts";
import { picture } from "../stubs/pictures.ts";
import type { Env } from "./fixtures.ts";

/** Called on every distinct screen the journey reaches, once its content has settled. */
export type OnScreen = (name: string) => Promise<void>;

const section = (page: Page, name: string) => page.getByRole("region", { name });

/** Setup code from the log, through to connected accounts. Returns signed in as the OIDC user. */
export async function firstStartToConnected(page: Page, env: Env, onScreen: OnScreen): Promise<void> {
  await page.goto(env.url);
  await expect(page.getByRole("heading", { name: "Set up whatsit" })).toBeVisible();
  await onScreen("setup");

  await page.getByLabel("Setup code").fill("WRNG-WRNG-WRNG");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("alert")).toContainText(/not correct/i);
  await onScreen("setup-wrong-code");

  await page.getByLabel("Setup code").fill(await env.setupCode());
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { name: "Hello, Setup admin" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Still to do" })).toBeVisible();
  // Sign-in comes first, and nothing personal can be connected before it is active.
  await expect(page.getByRole("listitem").first()).toContainText("Set up sign-in");
  await expect(page.getByText(/Connect your/)).toHaveCount(0);
  await onScreen("home-todo");

  await page.getByRole("link", { name: "Settings" }).first().click();
  await expect(page.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
  await expect(page.getByLabel("Public address")).toHaveValue(env.url);
  await onScreen("settings-first");

  await section(page, "Sign-in").getByRole("button", { name: "Save" }).click();
  await expect(section(page, "Sign-in").getByText("Saved", { exact: true })).toBeVisible();
  await page.getByLabel("Homebox address").fill(env.homebox.url);
  await page.getByLabel("Paperless address").fill(env.paperless.url);
  await section(page, "Servers").getByRole("button", { name: "Save" }).click();
  await expect(section(page, "Servers").getByText("Saved", { exact: true })).toBeVisible();

  await page.getByLabel("Issuer address").fill(env.oidc.issuer);
  await page.getByLabel("Client ID").fill(OIDC_CLIENT_ID);
  await page.getByLabel("Client secret").fill(OIDC_CLIENT_SECRET);
  await page.getByLabel("Admin group").fill(OIDC_ADMIN_GROUP);
  await onScreen("settings-sign-in");

  await page.getByRole("button", { name: "Test sign-in" }).click();
  await expect(page.getByRole("dialog", { name: "Test sign-in" })).toBeVisible();
  await onScreen("settings-test-dialog");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByText("Sign-in test passed")).toBeVisible();
  await expect(page.locator(".acct-name")).toHaveText(OIDC_USER);
  await onScreen("settings-test-passed");

  await page.getByRole("link", { name: "Connections" }).first().click();
  await expect(page.getByRole("heading", { name: "Connections", level: 1 })).toBeVisible();
  await expect(page.getByText("Not connected")).toHaveCount(2);
  await onScreen("connections-empty");

  await page.getByLabel("API key").fill("wrong-key");
  await page.getByRole("button", { name: "Connect", exact: true }).first().click();
  await expect(page.getByText(/rejected the token/i)).toBeVisible();
  await onScreen("connections-rejected");

  await page.getByLabel("API key").fill(HOMEBOX_TOKEN);
  await page.getByRole("button", { name: "Connect", exact: true }).first().click();
  await expect(page.getByText(HOMEBOX_ACCOUNT, { exact: true })).toBeVisible();
  await page.getByLabel("API token").fill(PAPERLESS_TOKEN);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByText(PAPERLESS_ACCOUNT, { exact: true })).toBeVisible();
  await onScreen("connections-connected");

  await page.getByRole("button", { name: "Disconnect" }).first().click();
  await expect(page.getByRole("dialog", { name: "Disconnect Homebox?" })).toBeVisible();
  await onScreen("connections-disconnect-dialog");
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await page.getByRole("link", { name: "Home" }).first().click();
  // Only the AI service is left; the servers and both accounts are done.
  await expect(page.getByRole("link", { name: /Choose an AI service/ })).toBeVisible();
  await expect(page.getByText(/Connect your/)).toHaveCount(0);
  await onScreen("home-connected");
}

/** Signed out, with the error banner a failed sign-in leaves. */
export async function signedOutScreens(page: Page, env: Env, onScreen: OnScreen): Promise<void> {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await onScreen("signed-out");
  await page.goto(`${env.url}/?sign_in_error=failed`);
  await expect(page.getByText("Sign-in didn't work")).toBeVisible();
  await onScreen("signed-out-error");
}

const SIGN_IN_SECTION = "Sign-in";

/** The shortest way to a signed-in admin with a Homebox key: setup code, sign-in provider, Homebox address and key. */
export async function quickStart(page: Page, env: Env, homebox: { url?: string; key?: string } = {}): Promise<void> {
  await page.goto(env.url);
  await page.getByLabel("Setup code").fill(await env.setupCode());
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { name: "Hello, Setup admin" })).toBeVisible();
  await page.getByRole("link", { name: "Settings" }).first().click();
  await expect(page.getByLabel("Public address")).toHaveValue(env.url);
  await section(page, SIGN_IN_SECTION).getByRole("button", { name: "Save" }).click();
  await expect(section(page, SIGN_IN_SECTION).getByText("Saved", { exact: true })).toBeVisible();
  await page.getByLabel("Homebox address").fill(homebox.url ?? env.homebox.url);
  await section(page, "Servers").getByRole("button", { name: "Save" }).click();
  await expect(section(page, "Servers").getByText("Saved", { exact: true })).toBeVisible();
  await page.getByLabel("Issuer address").fill(env.oidc.issuer);
  await page.getByLabel("Client ID").fill(OIDC_CLIENT_ID);
  await page.getByLabel("Client secret").fill(OIDC_CLIENT_SECRET);
  await page.getByLabel("Admin group").fill(OIDC_ADMIN_GROUP);
  await page.getByRole("button", { name: "Test sign-in" }).click();
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByText("Sign-in test passed")).toBeVisible();
  await connectHomebox(page, homebox.key ?? HOMEBOX_TOKEN);
  await page.getByRole("link", { name: "Home" }).first().click();
  await expect(page.getByRole("link", { name: "Shoot", exact: true })).toBeVisible();
}

export async function connectHomebox(page: Page, key: string): Promise<void> {
  await page.getByRole("link", { name: "Connections" }).first().click();
  await page.getByLabel("API key").fill(key);
  await page.getByRole("button", { name: "Connect", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Disconnect" }).first()).toBeVisible();
}

/** Signs in on the sign-in screen as one of the provider's people, then connects Homebox if a key is given. */
export async function signInAs(page: Page, env: Env, who: "olive" | "bea", key?: string): Promise<void> {
  env.oidc.signInAs(who);
  await page.goto(env.url);
  await page.getByRole("link", { name: "Sign in" }).click();
  await expect(page.locator(".acct-name")).toBeVisible();
  if (key) {
    await connectHomebox(page, key);
    await page.getByRole("link", { name: "Home" }).first().click();
  }
}

export interface Seeded {
  sid: string;
  /** Every photo's id, in the order they were sent. */
  photos: string[];
  /** The items (groups), each with its photo ids. */
  groups: string[][];
}

/**
 * A session made through the same calls the phone makes: `shape` is the number of photos in each item.
 * Item numbers listed in `broken` get bytes that are not a picture, which whatsit keeps but cannot show.
 */
export async function seedSession(page: Page, env: Env, shape: number[], opts: { collection?: string; broken?: number[]; place?: string[] } = {}): Promise<Seeded> {
  const sid = randomUUID();
  const api = `${env.url}/api/v1`;
  const ok = async (r: Awaited<ReturnType<Page["request"]["put"]>>) => expect(r.status(), await r.text()).toBeLessThan(300);
  await ok(await page.request.put(`${api}/sessions/${sid}`, { data: { collection_id: opts.collection ?? COLLECTION_HOME } }));
  const groups: string[][] = [];
  const photos: string[] = [];
  let seq = 1;
  for (const [i, count] of shape.entries()) {
    const gid = randomUUID();
    const place = opts.place && i % 2 === 0 ? opts.place : [];
    await ok(await page.request.put(`${api}/sessions/${sid}/groups/${gid}`, { data: { place_id: place.length ? randomUUID() : null, place_path: place } }));
    groups.push([]);
    for (let k = 0; k < count; k++, seq++) {
      const pid = randomUUID();
      const taken = new Date(Date.UTC(2026, 11, 12, 10, 0, seq)).toISOString();
      const data = opts.broken?.includes(i + 1) ? Buffer.from("this is not a picture") : picture(seq);
      await ok(await page.request.put(`${api}/sessions/${sid}/photos/${pid}?group=${gid}&taken_at=${encodeURIComponent(taken)}&seq=${seq}`, { data, headers: { "content-type": "image/jpeg" } }));
      groups[i].push(pid);
      photos.push(pid);
    }
  }
  return { sid, photos, groups };
}

/** The contact sheet, the shoot screen and Home with shoots on it, in each state a person can meet. Signed in with Homebox connected. */
export async function sheetScreens(page: Page, env: Env, onScreen: OnScreen): Promise<void> {
  const frames = page.locator("[data-frame]");

  // A shoot with nothing in it yet.
  const empty = await seedSession(page, env, []);
  await page.goto(`${env.url}/sessions/${empty.sid}`);
  await expect(page.getByRole("heading", { name: "No photos yet" })).toBeVisible();
  await onScreen("sheet-empty");

  // A shoot with several items, one that can't be opened, and places.
  const full = await seedSession(page, env, [1, 3, 1, 2, 1, 1, 2, 1], { broken: [3], place: ["Garage", "Shelf 2"] });
  await page.goto(`${env.url}/sessions/${full.sid}`);
  await expect(frames).toHaveCount(8);
  await expect(page.getByText("Can't be shown")).toBeVisible();
  await expect(page.locator(".sheet img")).toHaveCount(7);
  await onScreen("sheet");

  await frames.nth(1).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog", { name: "Item 2, photo 1 of 3" })).toBeVisible();
  await onScreen("sheet-viewer");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await frames.nth(2).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog").getByText("This photo can't be shown, but whatsit has kept it.")).toBeVisible();
  await onScreen("sheet-viewer-unreadable");
  await page.keyboard.press("Escape");

  await frames.nth(4).click(); // a tap opens it on a phone; on a wide screen it is shown beside the sheet
  await page.getByRole("button", { name: /^Remove photo/ }).first().click();
  await expect(page.getByText("Photo removed.")).toBeVisible();
  await onScreen("sheet-undo");
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(frames).toHaveCount(8);

  // No signal while the page is open: what is shown stays, and says it may be out of date.
  await page.context().setOffline(true);
  await expect(page.getByText(/No signal\. What you see may be out of date/)).toBeVisible({ timeout: 15_000 });
  await onScreen("sheet-offline");
  await page.context().setOffline(false);
  await expect(page.getByText(/No signal/)).toHaveCount(0, { timeout: 15_000 });

  // Home lists the shoots, newest first.
  await page.goto(env.url);
  await expect(page.getByRole("list", { name: "Recent shoots" }).getByRole("listitem")).toHaveCount(2);
  await expect(page.getByRole("list", { name: "Recent shoots" }).locator("img")).toHaveCount(1);
  await onScreen("home-recent");

  // The shoot screen, with the phone's own camera and with the one on the screen.
  await page.getByRole("link", { name: "Shoot", exact: true }).click();
  await expect(page.getByRole("button", { name: "Take photo" })).toBeVisible();
  await onScreen("shoot-phone-camera");
  await page.getByRole("button", { name: "Show camera here" }).click();
  await expect(page.getByLabel("Camera")).toBeVisible();
  await expect(page.getByRole("button", { name: "Take photo" })).not.toHaveAttribute("aria-disabled", "true");
  await onScreen("shoot-live-camera");
  await page.getByRole("button", { name: "Use the phone's camera" }).click(); // as it was
  await page.getByRole("button", { name: /^Done/ }).click();
  await expect(page.getByRole("heading", { name: /^Hello,/ })).toBeVisible();
}
