import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeCamera, noCamera } from "../test/camera.ts";
import { useCamera } from "./useCamera.ts";
import * as still from "./still.ts";

afterEach(() => {
  noCamera();
  vi.restoreAllMocks();
});

function open(on = true) {
  const video = document.createElement("video");
  const view = renderHook(({ on }) => {
    const cam = useCamera(on);
    cam.videoRef.current = video;
    return cam;
  }, { initialProps: { on } });
  return { ...view, video };
}

describe("useCamera", () => {
  it("asks for the rear camera, large, without sound", async () => {
    const cam = fakeCamera();
    const { result } = open();
    expect(result.current.state).toBe("starting");
    await waitFor(() => expect(result.current.state).toBe("live"));
    expect(cam.asked).toHaveBeenCalledWith({
      video: { facingMode: { ideal: "environment" }, width: { ideal: 4032 }, height: { ideal: 3024 } },
      audio: false,
    });
  });

  it("stops the camera when hidden, and starts it again when visible", async () => {
    const cam = fakeCamera();
    const { result } = open();
    await waitFor(() => expect(result.current.state).toBe("live"));
    act(() => cam.visibility("hidden"));
    expect(cam.live()).toHaveLength(0);
    expect(result.current.state).toBe("stopped");
    act(() => cam.visibility("visible"));
    await waitFor(() => expect(result.current.state).toBe("live"));
    expect(cam.live()).toHaveLength(1);
  });

  it("stops the camera when it is switched off", async () => {
    const cam = fakeCamera();
    const { result, rerender } = open();
    await waitFor(() => expect(result.current.state).toBe("live"));
    rerender({ on: false });
    expect(cam.live()).toHaveLength(0);
  });

  it("a track that ends sets stopped, takes no picture, and restart brings it back", async () => {
    const cam = fakeCamera();
    const draw = vi.spyOn(still, "drawStill").mockResolvedValue(new Blob(["x"]));
    const { result } = open();
    await waitFor(() => expect(result.current.state).toBe("live"));
    await expect(result.current.takeStill()).resolves.toBeInstanceOf(Blob);
    act(() => cam.tracks[0].die());
    expect(result.current.state).toBe("stopped");
    draw.mockClear();
    await expect(result.current.takeStill()).rejects.toThrow();
    expect(draw).not.toHaveBeenCalled();
    act(() => result.current.restart());
    await waitFor(() => expect(result.current.state).toBe("live"));
  });

  it("a muted track sets stopped", async () => {
    const cam = fakeCamera();
    const { result } = open();
    await waitFor(() => expect(result.current.state).toBe("live"));
    act(() => {
      cam.tracks[0].muted = true;
      cam.tracks[0].dispatchEvent(new Event("mute"));
    });
    expect(result.current.state).toBe("stopped");
    await expect(result.current.takeStill()).rejects.toThrow();
  });

  it("is not live, so the shutter stays off, until the video has a picture", async () => {
    const cam = fakeCamera();
    Object.defineProperty(HTMLMediaElement.prototype, "readyState", { configurable: true, get: () => 1 });
    const draw = vi.spyOn(still, "drawStill").mockResolvedValue(new Blob(["x"]));
    const { result, video } = open();
    await waitFor(() => expect(cam.asked).toHaveBeenCalled());
    await act(async () => void (await new Promise((r) => setTimeout(r, 30))));
    expect(result.current.state).toBe("starting");
    await expect(result.current.takeStill()).rejects.toThrow();
    expect(draw).not.toHaveBeenCalled();
    Object.defineProperty(HTMLMediaElement.prototype, "readyState", { configurable: true, get: () => 4 });
    act(() => void video.dispatchEvent(new Event("loadeddata")));
    expect(result.current.state).toBe("live");
    await expect(result.current.takeStill()).resolves.toBeInstanceOf(Blob);
  });

  it.each([
    ["NotAllowedError", "denied"],
    ["SecurityError", "denied"],
    ["NotFoundError", "missing"],
    ["NotReadableError", "stopped"],
  ])("%s reads as %s", async (error, state) => {
    fakeCamera({ error });
    const { result } = open();
    await waitFor(() => expect(result.current.state).toBe(state));
  });

  it("a phone with no camera at all reads as missing", async () => {
    noCamera();
    const { result } = open();
    await waitFor(() => expect(result.current.state).toBe("missing"));
  });
});
