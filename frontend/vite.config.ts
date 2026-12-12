/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The dev server proxies /api to the backend; WHATSIT_API only matters while developing.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": { target: process.env.WHATSIT_API ?? "http://localhost:8000" } },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: true,
  },
});
