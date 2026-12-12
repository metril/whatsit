/// <reference types="vitest/config" />
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig, transformWithOxc } from "vite";
import type { Plugin } from "vite";
import react from "@vitejs/plugin-react";

// The font is under the SIL Open Font License, which asks for its text to travel with the font.
const fontLicense = (): Plugin => ({
  name: "font-license",
  generateBundle() {
    this.emitFile({
      type: "asset",
      fileName: "licenses/familjen-grotesk-OFL.txt",
      source: readFileSync(join(import.meta.dirname, "node_modules/@fontsource-variable/familjen-grotesk/LICENSE")),
    });
  },
});

// The service worker is written by hand in src/sw.ts. The build gives it the list of files to keep on the phone.
const serviceWorker = (): Plugin => {
  let publicDir = "";
  return {
    name: "service-worker",
    apply: "build",
    configResolved(config) {
      publicDir = config.publicDir;
    },
    async generateBundle(_, bundle) {
      const own = (dir: string, prefix = ""): string[] =>
        readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? own(join(dir, e.name), `${prefix}${e.name}/`) : [`${prefix}${e.name}`]));
      const built = Object.keys(bundle).filter((f) => !f.endsWith(".map") && !f.startsWith("licenses/") && f !== "sw.js");
      const copied = publicDir ? own(publicDir) : [];
      const files = [...new Set([...built, ...copied])].sort().map((f) => `/${f}`);
      const { code } = await transformWithOxc(readFileSync(join(import.meta.dirname, "src/sw.ts"), "utf8"), "sw.ts");
      this.emitFile({ type: "asset", fileName: "sw.js", source: `const __WHATSIT_FILES__ = ${JSON.stringify(files)};\n${code}` });
    },
  };
};

// The dev server proxies /api to the backend started with `whatsit serve --port 8000`.
export default defineConfig({
  plugins: [react(), fontLicense(), serviceWorker()],
  build: { license: true }, // writes .vite/license.md for the bundled packages
  server: {
    proxy: { "/api": { target: "http://127.0.0.1:8000" } },
  },
  test: {
    environment: "jsdom",
    // The same address the fake backend saves as the public address.
    environmentOptions: { jsdom: { url: "https://whatsit.example.com/" } },
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: true,
  },
});
