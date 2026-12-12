import { vi } from "vitest";

/** A camera that behaves like the phone's: tracks that can end, a video that is ready, and a stream you can count. */
export function fakeCamera(opts: { error?: string } = {}) {
  const tracks: FakeTrack[] = [];
  class FakeTrack extends EventTarget {
    readyState: "live" | "ended" = "live";
    muted = false;
    stop = vi.fn(() => {
      this.readyState = "ended";
    });
    /** The phone took the camera away. */
    die() {
      this.readyState = "ended";
      this.dispatchEvent(new Event("ended"));
    }
  }
  const asked = vi.fn();
  const c = {
    tracks,
    asked,
    error: opts.error ?? null,
    live: () => tracks.filter((t) => t.readyState === "live"),
    /** Hide or show the page, as the phone does when it locks or another app opens. */
    visibility(state: "hidden" | "visible") {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
      document.dispatchEvent(new Event("visibilitychange"));
    },
  };
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: async (constraints: unknown) => {
        asked(constraints);
        if (c.error) throw Object.assign(new Error(c.error), { name: c.error });
        const t = new FakeTrack();
        tracks.push(t);
        return { getTracks: () => [t], getVideoTracks: () => [t] } as unknown as MediaStream;
      },
    },
  });
  // jsdom has no media: say the picture is ready and that playing works.
  Object.defineProperty(HTMLMediaElement.prototype, "readyState", { configurable: true, get: () => 4 });
  HTMLMediaElement.prototype.play = vi.fn(() => Promise.resolve());
  return c;
}

export function noCamera() {
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: undefined });
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
}
