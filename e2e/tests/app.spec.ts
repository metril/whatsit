import { AxeBuilder } from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { HOMEBOX_ACCOUNT } from "../stubs/homebox.ts";
import { OIDC_USER } from "../stubs/oidc.ts";
import { PAPERLESS_ACCOUNT } from "../stubs/paperless.ts";
import { expect, test } from "./fixtures.ts";
import { firstStartToConnected, sheetScreens, signedOutScreens } from "./journey.ts";

const none = async () => {};

async function screenshot(page: Page, info: TestInfo, name: string) {
  // Sticky and fixed parts are drawn where the page is scrolled to: show the true top of the page.
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur?.();
    window.scrollTo(0, 0);
  });
  const path = info.outputPath(`${info.project.name}-${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await info.attach(`${info.project.name}-${name}`, { path, contentType: "image/png" });
}

test("first start to connected", async ({ page, env }) => {
  await firstStartToConnected(page, env, none);
  await page.getByRole("link", { name: "Settings" }).first().click();
  await expect(page.getByText(`whatsit ${process.env.E2E_VERSION ?? "dev"}`)).toBeVisible();
});

test("no accessibility violations", async ({ page, env }, info) => {
  const checked: string[] = [];
  const check = async (name: string) => {
    // The app's own transitions are off (reduced motion), so what axe sees is the final state.
    const { violations } = await new AxeBuilder({ page }).analyze();
    const summary = violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
    expect.soft(summary, `axe on "${name}"`).toEqual([]);
    await screenshot(page, info, name);
    checked.push(name);
  };
  await firstStartToConnected(page, env, check);
  await sheetScreens(page, env, check);
  await signedOutScreens(page, env, check);
  expect(checked.length).toBeGreaterThanOrEqual(23);
});

test("no sideways scrolling", async ({ page, env }) => {
  const check = async (name: string) => {
    const overflow = await page.evaluate(() => ({
      page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      body: document.body.scrollWidth - document.documentElement.clientWidth,
    }));
    expect.soft(overflow, `sideways scroll on "${name}"`).toEqual({ page: 0, body: 0 });
  };
  await firstStartToConnected(page, env, check);
  await sheetScreens(page, env, check);
  await signedOutScreens(page, env, check);
});

test("sign out leaves the signed-in screens, and signing in again returns", async ({ page, env }) => {
  await firstStartToConnected(page, env, none);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
  await expect(page.locator(".acct-name")).toHaveCount(0);

  // Deep links and reloads stay signed out, and the API agrees.
  for (const path of ["/settings", "/connections", "/"]) {
    await page.goto(env.url + path);
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
  }
  for (const path of ["/api/v1/settings", "/api/v1/me/connections"]) {
    expect((await page.request.get(env.url + path)).status()).toBe(401);
  }
  expect((await (await page.request.get(`${env.url}/api/v1/auth/me`)).json()).state).toBe("signed_out");

  await page.getByRole("link", { name: "Sign in" }).click();
  await expect(page.locator(".acct-name")).toHaveText(OIDC_USER);
});

test("a restart keeps settings and connections", async ({ page, env }) => {
  await firstStartToConnected(page, env, none);
  await env.restart();
  // Sign-in is active, so the restart does not print a second setup code.
  expect((await env.logs()).match(/Setup code: /g)).toHaveLength(1);

  await page.reload();
  await expect(page.locator(".acct-name")).toHaveText(OIDC_USER);
  await page.getByRole("link", { name: "Settings" }).first().click();
  await expect(page.getByLabel("Public address")).toHaveValue(env.url);
  await expect(page.getByLabel("Homebox address")).toHaveValue(env.homebox.url);
  await expect(page.getByLabel("Paperless address")).toHaveValue(env.paperless.url);
  await expect(page.getByLabel("Issuer address")).toHaveValue(env.oidc.issuer);
  await expect(page.getByRole("heading", { name: /Your sign-in provider/ }).getByText("Active")).toBeVisible();
  await page.getByRole("link", { name: "Connections" }).first().click();
  await expect(page.getByText(HOMEBOX_ACCOUNT, { exact: true })).toBeVisible();
  await expect(page.getByText(PAPERLESS_ACCOUNT, { exact: true })).toBeVisible();
});

test("headers: security on everything, caching by file type", async ({ env }) => {
  const get = async (path: string) => fetch(env.url + path);
  const index = await get("/");
  const assetPath = /\/assets\/[^"']+\.js/.exec(await index.text())?.[0];
  expect(assetPath, "index.html links a script under /assets").toBeTruthy();
  const asset = await get(assetPath!);
  const missing = await get("/assets/not-there.js");
  const health = await get("/api/v1/health");
  expect(index.headers.get("cache-control")).toBe("no-cache");
  expect(asset.headers.get("cache-control")).toBe("public, max-age=31536000, immutable");
  expect(missing.status).toBe(404);
  expect(missing.headers.get("content-type")).toContain("application/json");
  expect((await get("/some/deep/link")).headers.get("cache-control")).toBe("no-cache");
  for (const r of [index, asset, missing, health]) {
    expect(r.headers.get("content-security-policy")).toContain("default-src 'self'");
    expect(r.headers.get("content-security-policy")).not.toContain("unsafe");
    expect(r.headers.get("x-content-type-options")).toBe("nosniff");
    expect(r.headers.get("referrer-policy")).toBe("same-origin");
    expect(r.headers.get("permissions-policy")).toBe("camera=(self)");
  }
  expect((await fetch(env.url + "/api/v1/health", { method: "HEAD" })).status).toBe(200);
});

test("licences are served", async ({ env }) => {
  for (const [path, text] of [
    ["/.vite/license.md", "Licenses"],
    ["/licenses/familjen-grotesk-OFL.txt", "SIL OPEN FONT LICENSE"],
  ]) {
    const r = await fetch(env.url + path);
    expect(r.status, path).toBe(200);
    expect(await r.text()).toContain(text);
  }
});
