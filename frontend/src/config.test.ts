import { expect, it } from "vitest";
import config from "../vite.config.ts?raw";

it("the dev proxy uses a fixed address, not an environment variable", () => {
  expect(config).not.toMatch(/process\.env/);
});
