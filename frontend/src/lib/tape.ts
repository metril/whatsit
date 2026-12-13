import type { Tape } from "../api/types.ts";

const FAMILY = { tze: "TZe", hse_2_1: "HSe 2:1", hse_3_1: "HSe 3:1" } as const;

/** "12 mm TZe" */
export const tapeName = (t: Tape) => `${t.width_mm} mm ${FAMILY[t.family]}`;
export const tapeKey = (t: Tape) => `${t.width_mm}|${t.family}`;
