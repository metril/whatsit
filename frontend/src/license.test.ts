// @vitest-environment node
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, beforeAll, expect, it } from "vitest";
import { build } from "vite";

let out = "";
beforeAll(async () => {
  out = mkdtempSync(join(tmpdir(), "whatsit-build-"));
  await build({ logLevel: "silent", build: { outDir: out, emptyOutDir: true } });
}, 60_000);
afterAll(() => rmSync(out, { recursive: true, force: true }));

it("the build lists the licences of what it bundles", () => {
  const file = join(out, ".vite", "license.md");
  expect(existsSync(file)).toBe(true);
  expect(readFileSync(file, "utf8")).toMatch(/react/i);
});

it("the build carries the font's licence text", () => {
  const text = readFileSync(join(out, "licenses", "familjen-grotesk-OFL.txt"), "utf8");
  expect(text).toContain("SIL OPEN FONT LICENSE Version 1.1");
});
