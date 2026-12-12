import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";
import { HOMEBOX_ACCOUNT, HOMEBOX_TOKEN } from "../stubs/homebox.ts";
import { OIDC_ADMIN_GROUP, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_USER } from "../stubs/oidc.ts";
import { PAPERLESS_ACCOUNT, PAPERLESS_TOKEN } from "../stubs/paperless.ts";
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
