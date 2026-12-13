import { deflateSync } from "node:zlib";
import { json, listen, readBody } from "./listen.ts";
import type { Stub } from "./listen.ts";

export const LABELMAKER_KEY = "lm_stub-key-for-tests";

const crcTable = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
const crc = (buf: Buffer) => {
  let c = 0xffffffff;
  for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
};
const chunk = (type: string, data: Buffer) => {
  const body = Buffer.concat([Buffer.from(type), data]);
  const out = Buffer.alloc(8 + data.length + 4);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc(body), 8 + data.length);
  return out;
};

/** A generated tape picture: a frame, some bars for text and a square for the code. Not a real render. */
function tapePng(): Buffer {
  const w = 240;
  const h = 64;
  const raw = Buffer.alloc((w + 1) * h, 255);
  for (let y = 0; y < h; y++) {
    raw[y * (w + 1)] = 0;
    for (let x = 0; x < w; x++) {
      const frame = x < 2 || y < 2 || x >= w - 2 || y >= h - 2;
      const code = x >= 8 && x < 56 && y >= 8 && y < 56 && (Math.floor(x / 6) + Math.floor(y / 6)) % 2 === 0;
      const bar = x >= 68 && x < 220 && ((y >= 14 && y < 26) || (y >= 34 && y < 42 && x < 180));
      if (frame || code || bar) raw[y * (w + 1) + 1 + x] = 0;
    }
  }
  const head = Buffer.alloc(13);
  head.writeUInt32BE(w, 0);
  head.writeUInt32BE(h, 4);
  head.set([8, 0, 0, 0, 0], 8); // 8-bit grey, no interlace
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

export interface LabelMakerStub extends Stub {
  /** Every design it was asked to preview, in order. */
  previews: Record<string, unknown>[];
  /** The designs of every /print call, in the order sent. */
  printed: () => Record<string, unknown>[][];
  /** Every /print request, in order. */
  prints: { labels: Record<string, unknown>[]; authorization: string | undefined }[];
  /** The next this-many previews are turned down as an invalid design. */
  rejectPreviews: (n: number, message?: string) => void;
  /** The warnings every preview carries (none by default), as the real label maker words them. */
  warnings: { code: string; severity: "info" | "warning"; message: string; object_id: null }[];
  /** How the next print jobs end ("done" by default; "failed" shows what a failed print looks like). */
  jobStatus: "done" | "failed";
}

/** The label maker as whatsit sees it: what it offers, what it was asked to preview and print. */
export async function startLabelMaker(): Promise<LabelMakerStub> {
  const png = tapePng().toString("base64");
  const previews: Record<string, unknown>[] = [];
  const prints: LabelMakerStub["prints"] = [];
  let reject = 0;
  let message = "";
  const stub = await listen(async (req, res, url) => {
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const method = req.method ?? "GET";
    if (path === "/label-types") return json(res, 200, [{ type: "homebox_asset" }, { type: "homebox_location" }, { type: "text" }]);
    if (path === "/tapes") {
      return json(res, 200, [
        { nominal_mm: 9, family: "tze" },
        { nominal_mm: 12, family: "tze" },
        { nominal_mm: 24, family: "tze" },
      ]);
    }
    if (method === "POST" && path === "/render/preview") {
      const body = JSON.parse(await readBody(req)) as { definition: Record<string, unknown> };
      previews.push(body.definition);
      if (reject > 0) {
        reject -= 1;
        return json(res, 422, { error: { code: "invalid_design", message } });
      }
      return json(res, 200, { png_b64: png, png_width_px: 240, png_height_px: 64, length_mm: 40, min_feed_mm: 0, warnings: api.warnings });
    }
    if (method === "POST" && path === "/print") {
      const body = JSON.parse(await readBody(req)) as { labels: Record<string, unknown>[] };
      prints.push({ labels: body.labels, authorization: req.headers.authorization });
      return json(res, 202, { job_id: `job-${prints.length}` });
    }
    if (method === "GET" && path.startsWith("/print/jobs/")) return json(res, 200, { status: api.jobStatus, error: null });
    json(res, 404, { error: { code: "not_found", message: "no" } });
  });
  const api: LabelMakerStub = {
    ...stub,
    previews,
    prints,
    printed: () => prints.map((p) => p.labels),
    rejectPreviews: (n, text = "The name is too long for this tape.") => {
      reject = n;
      message = text;
    },
    warnings: [],
    jobStatus: "done",
  };
  return api;
}
