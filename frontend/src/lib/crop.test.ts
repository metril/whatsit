import { describe, expect, it } from "vitest";
import { cropGeometry } from "./crop.ts";

describe("crop geometry", () => {
  it("scales the picture up so the crop fills the frame", () => {
    const g = cropGeometry([0.25, 0.5, 0.5, 0.25], 2);
    expect(g.aspect).toBeCloseTo(4); // (0.5 * 2) / 0.25
    expect(g.width).toBeCloseTo(200);
    expect(g.height).toBeCloseTo(400);
    expect(g.left).toBeCloseTo(-50);
    expect(g.top).toBeCloseTo(-200);
  });
  it("the whole photo is the identity", () => {
    const g = cropGeometry([0, 0, 1, 1], 1.5);
    expect([g.aspect, g.width, g.height, g.left, g.top]).toEqual([1.5, 100, 100, 0, 0]);
  });
  it("a degenerate crop is the whole photo", () => {
    expect(cropGeometry([0.2, 0.2, 0, 0.5], 1).width).toBe(100);
  });
});
