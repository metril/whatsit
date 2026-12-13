import type { Box } from "../api/types.ts";

export interface CropGeometry {
  /** Width over height of the visible frame. */
  aspect: number;
  /** The photo's size, left and top inside that frame, in percent of the frame. */
  width: number;
  height: number;
  left: number;
  top: number;
}

/** Where to put a whole photo (width over height `ratio`) so only `crop` (fractions x, y, w, h) shows in a clipped frame. */
export function cropGeometry(crop: Box, ratio: number): CropGeometry {
  const [x, y, w, h] = crop;
  if (!(w > 0 && h > 0)) return { aspect: ratio, width: 100, height: 100, left: 0, top: 0 };
  return { aspect: (w / h) * ratio, width: 100 / w, height: 100 / h, left: (-x / w) * 100 + 0, top: (-y / h) * 100 + 0 };
}
