import { defineConfig, devices } from "@playwright/test";

// Each test starts its own container, data volume and stub servers on free ports, so tests
// share nothing and run in parallel. The projects are the sizes and themes under test.
const phone = { width: 390, height: 844 };
const desktop = { width: 1280, height: 800 };

// Chromium's fake camera stands in for the phone's: a moving test picture, with no permission prompt.
const camera = { launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] } };

// Tests tagged @phone run only where the phone is the point (light and dark phones, and WebKit);
// @webkit tests run only in WebKit, which has no fake camera; @contract tests need no browser at all.
export default defineConfig({
  testDir: "tests",
  fullyParallel: true,
  workers: process.env.CI ? 4 : "50%",
  timeout: 90_000,
  expect: { timeout: 10_000 },
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  outputDir: "test-results",
  use: { trace: "retain-on-failure", reducedMotion: "reduce", permissions: ["camera"], ...camera },
  projects: [
    { name: "phone-light", grepInvert: /@webkit|@contract/, use: { viewport: phone, colorScheme: "light" } },
    { name: "phone-dark", grepInvert: /@webkit|@contract|@phone|@both/, use: { viewport: phone, colorScheme: "dark" } },
    { name: "desktop-light", grepInvert: /@webkit|@contract|@phone|@both/, use: { viewport: desktop, colorScheme: "light" } },
    { name: "desktop-dark", grepInvert: /@webkit|@contract|@phone|@both/, use: { viewport: desktop, colorScheme: "dark" } },
    {
      name: "phone-webkit",
      grep: /@webkit|@both/,
      // WebKit has no fake camera, so these tests add photos from the library.
      use: { ...devices["Desktop Safari"], viewport: phone, colorScheme: "light", permissions: [], launchOptions: {} },
    },
    { name: "contract", grep: /@contract/, use: {} },
  ],
});
