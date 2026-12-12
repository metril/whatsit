import { afterEach, describe, expect, it, vi } from "vitest";
import { drawStill, fitWithin } from "./still.ts";

afterEach(() => vi.restoreAllMocks());

function video(w: number, h: number) {
  return { videoWidth: w, videoHeight: h } as HTMLVideoElement;
}

describe("fitWithin", () => {
  it("keeps a picture that is small enough and shrinks one over 16 megapixels, keeping its shape", () => {
    expect(fitWithin(4032, 3024)).toEqual({ width: 4032, height: 3024 }); // 12.2 MP
    const big = fitWithin(8000, 6000); // 48 MP
    expect(big.width * big.height).toBeLessThanOrEqual(16_000_000);
    expect(big.width / big.height).toBeCloseTo(8000 / 6000, 2);
  });
});

describe("drawStill", () => {
  function canvas(blob: Blob | null) {
    const draw = vi.fn();
    const toBlob = vi.fn((cb: BlobCallback) => cb(blob));
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: draw } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(toBlob as never);
    return { draw, toBlob };
  }

  it("draws the frame at its own size and asks for a JPEG at quality 0.92", async () => {
    const c = canvas(new Blob(["x"], { type: "image/jpeg" }));
    const out = await drawStill(video(4032, 3024));
    expect(out.type).toBe("image/jpeg");
    expect(c.draw).toHaveBeenCalledWith(expect.anything(), 0, 0, 4032, 3024);
    expect(c.toBlob).toHaveBeenCalledWith(expect.any(Function), "image/jpeg", 0.92);
  });

  it("never draws above 16 megapixels", async () => {
    const c = canvas(new Blob(["x"]));
    await drawStill(video(8000, 6000));
    const [, , , w, h] = c.draw.mock.calls[0] as number[];
    expect(w * h).toBeLessThanOrEqual(16_000_000);
  });

  it("rejects when there is no picture, or the picture is empty", async () => {
    canvas(new Blob(["x"]));
    await expect(drawStill(video(0, 0))).rejects.toThrow();
    canvas(null);
    await expect(drawStill(video(10, 10))).rejects.toThrow();
    canvas(new Blob([]));
    await expect(drawStill(video(10, 10))).rejects.toThrow();
  });
});
