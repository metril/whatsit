import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, limits, upload } from "./client.ts";

const defaults = { ...limits };
afterEach(() => {
  Object.assign(limits, defaults);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("upload calls", () => {
  it("reads a redirect that the browser hides (opaqueredirect, status 0) as signed out", async () => {
    vi.stubGlobal("fetch", async () => ({ type: "opaqueredirect", status: 0, ok: false, text: async () => "" }));
    const e = await upload.who().catch((x: unknown) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e).toMatchObject({ status: 401, code: "redirected" });
  });

  it("gives a slow photo more time on each try, but never more than 8 times the first allowance", async () => {
    limits.photoBaseMs = 1000;
    limits.bytesPerS = 1e9;
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      (_url: string, init: RequestInit) =>
        new Promise((_, reject) => init.signal?.addEventListener("abort", () => reject(Object.assign(new Error("stop"), { name: "AbortError" })))),
    );
    const timers = vi.spyOn(globalThis, "setTimeout");
    for (let i = 0; i < 7; i++) {
      const p = upload.photo(1, "s", "p-cap", { group: "g", takenAt: "t", seq: 1 }, new ArrayBuffer(4), "image/jpeg").catch((x: unknown) => x);
      await vi.advanceTimersByTimeAsync(100_000);
      expect(await p).toMatchObject({ code: "timeout" });
    }
    const waits = timers.mock.calls.map((c) => Number(c[1])).filter((ms) => ms >= 1000);
    expect(waits.slice(0, 4)).toEqual([1001, 2002, 4004, 8008]);
    expect(Math.max(...waits)).toBe(8008);
  });
});
