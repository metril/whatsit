/// <reference types="vitest/config" />
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig } from "vite";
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

// The dev server proxies /api to the backend started with `whatsit serve --port 8000`.
export default defineConfig({
  plugins: [react(), fontLicense()],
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
