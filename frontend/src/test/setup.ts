import "@testing-library/jest-dom/vitest";
import { IDBFactory } from "fake-indexeddb";
import { afterAll, afterEach, beforeAll, beforeEach } from "vitest";
import { cleanup } from "@testing-library/react";
import { server } from "./server.ts";

// Node's fetch needs absolute URLs; the app uses same-origin paths.
const realFetch = globalThis.fetch;
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) =>
  realFetch(typeof input === "string" ? new URL(input, window.location.href) : input, init)) as typeof fetch;

// A new database for every test, so nothing is shared between them or between parallel workers.
beforeEach(() => {
  globalThis.indexedDB = new IDBFactory();
});
beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterEach(() => {
  server.resetHandlers();
  if (typeof window === "undefined") return; // a test that runs in node, such as the build check
  cleanup();
  sessionStorage.clear();
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterAll(() => server.close());
