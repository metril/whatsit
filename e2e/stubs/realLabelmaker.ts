import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { promisify } from "node:util";

const run = promisify(execFile);
const docker = (...args: string[]) => run("docker", args, { maxBuffer: 16 * 1024 * 1024 });

/** The label maker at tag 3.1.0 (the tag has no "v"), pinned by digest. It runs a mock printer and needs no key by default. */
export const REAL_LABELMAKER_IMAGE = "ghcr.io/metril/brother-label-maker@sha256:de334041c6118be2d898f1c9cc16035e2bfb608b5416ab632981528a1c8cfb9f";

export interface RealLabelMaker {
  url: string;
  /** `/api/v1` calls to it, outside whatsit. */
  call: (method: string, path: string, body?: unknown) => Promise<{ status: number; json: any }>;
  stop: () => Promise<void>;
}

/** Starts a real label maker with its mock printer on a free port; the fixture shares one among the tests of a worker. */
export async function startRealLabelMaker(): Promise<RealLabelMaker> {
  const name = `whatsit-lm-${randomBytes(5).toString("hex")}`;
  await docker("run", "-d", "--name", name, "-p", "127.0.0.1::8000", REAL_LABELMAKER_IMAGE);
  const stop = async () => void (await docker("rm", "-f", name).catch(() => {}));
  try {
    const mapped = (await docker("port", name, "8000/tcp")).stdout.trim().split("\n")[0];
    const url = `http://127.0.0.1:${mapped.slice(mapped.lastIndexOf(":") + 1)}`;
    const deadline = Date.now() + 60_000;
    for (;;) {
      try {
        if ((await fetch(`${url}/api/v1/health`)).ok) break;
      } catch {
        // not up yet
      }
      if (Date.now() > deadline) throw new Error("the label maker did not start in 60 s");
      await new Promise((r) => setTimeout(r, 300));
    }
    return {
      url,
      stop,
      call: async (method, path, body) => {
        const res = await fetch(`${url}/api/v1${path}`, { method, headers: body === undefined ? {} : { "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
        const text = await res.text();
        let parsed: any;
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = text;
        }
        return { status: res.status, json: parsed };
      },
    };
  } catch (e) {
    await stop();
    throw e;
  }
}
