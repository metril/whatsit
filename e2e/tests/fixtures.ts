import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createServer } from "node:net";
import { promisify } from "node:util";
import { expect, test as base } from "@playwright/test";
import { startAi } from "../stubs/ai.ts";
import { QR_PROGRAM } from "../stubs/codes.ts";
import type { AiStub } from "../stubs/ai.ts";
import { startHomebox } from "../stubs/homebox.ts";
import { startLabelMaker } from "../stubs/labelmaker.ts";
import type { LabelMakerStub } from "../stubs/labelmaker.ts";
import type { HomeboxStub } from "../stubs/homebox.ts";
import type { Stub } from "../stubs/listen.ts";
import { startOidc } from "../stubs/oidc.ts";
import { startPaperless } from "../stubs/paperless.ts";
import type { PaperlessStub } from "../stubs/paperless.ts";
import { startRealHomebox } from "../stubs/realHomebox.ts";
import { startRealLabelMaker } from "../stubs/realLabelmaker.ts";
import type { RealLabelMaker } from "../stubs/realLabelmaker.ts";
import type { RealHomebox } from "../stubs/realHomebox.ts";

const run = promisify(execFile);
const docker = (...args: string[]) => run("docker", args, { maxBuffer: 16 * 1024 * 1024 });

// Which image is under test. Not an app setting: it only tells this harness what to run.
const IMAGE = process.env.E2E_IMAGE ?? "whatsit:e2e";
// E2E_SHOTS (read in prompts.spec.ts) is likewise test-only: a folder outside the repo where the
// screenshots are copied too. They are always attached to the report as well.

export interface Env {
  url: string;
  homebox: HomeboxStub;
  /** Paperless with each person's own documents, and a record of what was asked. */
  paperless: PaperlessStub;
  /** An OpenAI-compatible server that records everything it is sent. */
  ai: AiStub;
  /** A label maker that records the designs it previews and the labels it is asked to print. */
  labelmaker: LabelMakerStub;
  oidc: Stub & { issuer: string; signInAs: (who: "olive" | "bea") => void };
  logs: () => Promise<string>;
  setupCode: () => Promise<string>;
  restart: (afterStop?: () => void) => Promise<void>;
  /** Runs one write on the app's database, for a state the screens can't make: a prompt saved under an older default. Restart the app after, as it reads prompts once. */
  sql: (statement: string, ...args: string[]) => Promise<void>;
  /** The save steps of a draft as the app's database holds them, for a failure report. */
  saveSteps: (draftId: string) => Promise<string>;
  /** A QR code with this text as a JPEG, drawn inside the app's container with the library it reads codes with. */
  qr: (text: string) => Promise<Buffer>;
  /** The test saves items to the stub Homebox, so its writes are expected; every other test fails on one. */
  allowSaves: () => void;
  /** The test presses Print, so labels reaching the label maker are expected; every other test fails on one. */
  allowPrints: () => void;
}

async function freePort(): Promise<number> {
  return new Promise((ok, fail) => {
    const server = createServer();
    server.once("error", fail);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as { port: number };
      server.close(() => ok(port));
    });
  });
}

class AppExited extends Error {}

/** `exited` says the container has stopped, so there is nothing to wait for. */
async function waitHealthy(url: string, exited?: () => Promise<boolean>): Promise<void> {
  const deadline = Date.now() + 60_000;
  for (;;) {
    try {
      const r = await fetch(`${url}/api/v1/health`);
      if (r.ok) return;
    } catch {
      // not up yet
    }
    // Not healthy: still starting, or stopped (its port taken first), or the port is another server's.
    if (exited && (await exited())) throw new AppExited("the app exited before it became healthy");
    if (Date.now() > deadline) throw new Error("the app did not become healthy in 60 s");
    await new Promise((r) => setTimeout(r, 200));
  }
}

export const test = base.extend<{ env: Env }, { realHomebox: RealHomebox; realLabelMaker: RealLabelMaker }>({
  // One real Homebox for every test in a worker that wants it: Homebox limits sign-ins, so its two people are made once.
  realHomebox: [
    async ({}, use) => {
      const hb = await startRealHomebox();
      try {
        await use(hb);
      } finally {
        await hb.stop();
      }
    },
    { scope: "worker" },
  ],

  // One real label maker (mock printer) for every test in a worker that wants it.
  realLabelMaker: [
    async ({}, use) => {
      const lm = await startRealLabelMaker();
      try {
        await use(lm);
      } finally {
        await lm.stop();
      }
    },
    { scope: "worker" },
  ],

  // Every test fails if the browser reports a Content Security Policy violation.
  page: async ({ page }, use) => {
    const violations: string[] = [];
    await page.addInitScript(() => {
      document.addEventListener("securitypolicyviolation", (e) => {
        console.error(`CSP violation: ${e.violatedDirective} ${e.blockedURI}`);
      });
    });
    page.on("console", (message) => {
      if (/Content Security Policy|CSP violation/i.test(message.text())) violations.push(message.text());
    });
    await use(page);
    expect(violations, "Content Security Policy violations").toEqual([]);
  },

  env: async ({}, use, testInfo) => {
    const id = randomBytes(5).toString("hex");
    const name = `whatsit-e2e-${id}`;
    const volumes = ["data", "photos", "cache"].map((kind) => `whatsit-e2e-${id}-${kind}`);
    const stubs: Stub[] = [];
    let url = "";
    try {
      const homebox = await startHomebox();
      stubs.push(homebox);
      const paperless = await startPaperless();
      stubs.push(paperless);
      const ai = await startAi();
      stubs.push(ai);
      const labelmaker = await startLabelMaker();
      stubs.push(labelmaker);
      const oidc = await startOidc();
      stubs.push(oidc);
      for (const volume of volumes) await docker("volume", "create", volume);
      // Host networking lets the container reach the loopback stubs and the browser reach the
      // app at the same address, which the sign-in redirect needs. The port is the app's own flag.
      // A port found free can be taken before the app binds it (another test's connection may use
      // it as its own source port), and the app then exits: start again on a new port.
      const exited = async () => (await docker("inspect", "--format", "{{.State.Running}}", name)).stdout.trim() !== "true";
      const logs = async () => {
        const out = await docker("logs", name);
        return out.stdout + out.stderr;
      };
      for (let attempt = 1; ; attempt++) {
        const port = await freePort();
        url = `http://127.0.0.1:${port}`;
        await docker(
          "run", "-d", "--name", name, "--network", "host", "--read-only", "--tmpfs", "/tmp",
          "--user", "1000:1000", "-v", `${volumes[0]}:/data`,
          "-v", `${volumes[1]}:/photos`, "-v", `${volumes[2]}:/cache`, IMAGE, "whatsit", "serve",
          "--host", "127.0.0.1", "--port", String(port),
        );
        try {
          await waitHealthy(url, exited);
          break;
        } catch (error) {
          // The start-up log and the container's state say why, and are gone once the container is removed.
          const state = await docker("inspect", "--format", "{{json .State}}", name).then((o) => o.stdout, (e) => String(e));
          const log = await logs().catch((e) => String(e));
          await testInfo.attach(`whatsit-start-state-${attempt}`, { body: state, contentType: "application/json" }).catch(() => {});
          await testInfo.attach(`whatsit-start-log-${attempt}`, { body: log, contentType: "text/plain" }).catch(() => {});
          if (attempt >= 3 || !(error instanceof AppExited) || !/address already in use/i.test(log)) throw error;
          await docker("rm", "-f", name);
        }
      }
      let saves = false;
      let prints = false;
      const env: Env = {
        allowSaves: () => {
          saves = true;
        },
        allowPrints: () => {
          prints = true;
        },
        url,
        labelmaker,
        homebox,
        paperless,
        ai,
        oidc,
        logs,
        setupCode: async () => {
          const match = /Setup code: (\S+)/.exec(await logs());
          if (!match) throw new Error("no setup code in the container log");
          return match[1];
        },
        sql: async (statement, ...args) => {
          const code = "import sqlite3,sys;c=sqlite3.connect('/data/whatsit.db');c.execute(sys.argv[1],sys.argv[2:]);c.commit()";
          await docker("exec", name, "python", "-I", "-c", code, statement, ...args);
        },
        saveSteps: async (draftId) => {
          const code = "import sqlite3,sys,json;c=sqlite3.connect('file:/data/whatsit.db?mode=ro',uri=True);print(json.dumps([dict(zip(['step','homebox_id','marker','outcome','attempts'],r)) for r in c.execute('select step,homebox_id,marker,outcome,attempts from save_steps where draft_id=? order by step',(sys.argv[1],))]))";
          return (await docker("exec", name, "python", "-I", "-c", code, draftId)).stdout.trim();
        },
        qr: async (text) => Buffer.from((await docker("exec", name, "python", "-I", "-c", QR_PROGRAM, text)).stdout.trim(), "base64"),
        restart: async (afterStop) => {
          await docker("stop", "--time", "2", name); // returns once the container has exited
          afterStop?.();
          await docker("start", name);
          await waitHealthy(url);
        },
      };
      await use(env);
      if (testInfo.status !== testInfo.expectedStatus) await testInfo.attach("whatsit-log", { body: await logs(), contentType: "text/plain" }).catch(() => {});
      if (!saves) expect(homebox.unapproved(), "whatsit wrote to Homebox without being asked to make a place").toEqual([]);
      if (!prints) expect(labelmaker.prints, "whatsit printed without a test allowing it").toEqual([]);
    } finally {
      await docker("rm", "-f", name).catch(() => {});
      await docker("volume", "rm", "-f", ...volumes).catch(() => {});
      await Promise.all(stubs.map((s) => s.close()));
    }
  },
});

export { expect };
