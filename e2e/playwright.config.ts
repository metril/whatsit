import { defineConfig } from "@playwright/test";

// Each test starts its own container, data volume and stub servers on free ports, so tests
// share nothing and run in parallel. The four projects are the sizes and themes under test.
const phone = { width: 390, height: 844 };
const desktop = { width: 1280, height: 800 };

export default defineConfig({
  testDir: "tests",
  fullyParallel: true,
  workers: process.env.CI ? 4 : "50%",
  timeout: 90_000,
  expect: { timeout: 10_000 },
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  outputDir: "test-results",
  use: { trace: "retain-on-failure", reducedMotion: "reduce" },
  projects: [
    { name: "phone-light", use: { viewport: phone, colorScheme: "light" } },
    { name: "phone-dark", use: { viewport: phone, colorScheme: "dark" } },
    { name: "desktop-light", use: { viewport: desktop, colorScheme: "light" } },
    { name: "desktop-dark", use: { viewport: desktop, colorScheme: "dark" } },
  ],
});
