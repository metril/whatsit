/// <reference types="vitest/config" />
import { createHash } from "node:crypto";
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
      const text = readFileSync(join(import.meta.dirname, "src/sw.ts"), "utf8");
      const { code } = await transformWithOxc(text, "sw.ts");
      // Names the store: any change to a built file, a public file or the worker itself makes a new one.
      const hash = createHash("sha256").update(text);
      for (const f of built) {
        const item = bundle[f];
        hash.update(f).update(item.type === "chunk" ? item.code : item.source);
      }
      for (const f of copied) hash.update(f).update(readFileSync(join(publicDir, f)));
      const build = hash.digest("hex").slice(0, 16);
      this.emitFile({ type: "asset", fileName: "sw.js", source: `const __WHATSIT_FILES__ = ${JSON.stringify(files)};\nconst __WHATSIT_BUILD__ = ${JSON.stringify(build)};\n${code}` });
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
