import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { promisify } from "node:util";

const run = promisify(execFile);
const docker = (...args: string[]) => run("docker", args, { maxBuffer: 16 * 1024 * 1024 });

/** Homebox 0.27.1, pinned by digest, so what these tests learn about it cannot change under them. */
export const REAL_HOMEBOX_IMAGE = "ghcr.io/sysadminsmedia/homebox@sha256:9d0b64776c694f018c0ca06faf52105a33ca376024f46bb58e6ab0e2b728bb61";

export interface RealPerson {
  email: string;
  password: string;
  /** A key made for whatsit, as a person would paste it into Connections. */
  key: string;
  keyId: string;
  /** The collection Homebox made for the person when they registered. */
  collectionId: string;
  /** The person's sign-in token, used only to manage keys. */
  bearer: string;
}

export interface RealHomebox {
  url: string;
  a: RealPerson;
  b: RealPerson;
  /** Another person with a collection and a key of their own, so that a test can use one nobody else touches. */
  newPerson: (who: string) => Promise<RealPerson>;
  /** A second key for a person already made (Homebox limits how many people can register), so that a test can delete one nobody else uses. */
  newKey: (who: RealPerson) => Promise<RealPerson>;
  /** Deletes a person's key, as they would in Homebox. */
  deleteKey: (who: RealPerson) => Promise<void>;
  /** What the Homebox container has logged, for a test report. */
  logs: () => Promise<string>;
  stop: () => Promise<void>;
}

export async function dockerAvailable(): Promise<boolean> {
  try {
    await docker("info", "--format", "{{.ServerVersion}}");
    return true;
  } catch {
    return false;
  }
}

async function call(base: string, method: string, path: string, init: { bearer?: string; json?: unknown; form?: Record<string, string> } = {}) {
  const headers: Record<string, string> = {};
  if (init.bearer) headers.authorization = init.bearer;
  let body: string | undefined;
  if (init.json !== undefined) {
    headers["content-type"] = "application/json";
    body = JSON.stringify(init.json);
  } else if (init.form) {
    headers["content-type"] = "application/x-www-form-urlencoded";
    body = new URLSearchParams(init.form).toString();
  }
  // Homebox limits how fast people can register and sign in: when it says so, wait for the limit to lift.
  const deadline = Date.now() + 120_000;
  let res = await fetch(`${base}/api/v1${path}`, { method, headers, body });
  while (res.status === 429 && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 2000));
    res = await fetch(`${base}/api/v1${path}`, { method, headers, body });
  }
  const text = await res.text();
  if (!res.ok) throw new Error(`Homebox ${method} ${path} answered ${res.status}: ${text.slice(0, 200)}`);
  return text ? (JSON.parse(text) as unknown) : undefined;
}

/**
 * Starts a real Homebox with throwaway data on a free port, with two people who each have a
 * collection and a key. Homebox limits sign-ins, so each person signs in once and the result is reused.
 */
export async function startRealHomebox(): Promise<RealHomebox> {
  const name = `whatsit-hb-${randomBytes(5).toString("hex")}`;
  // Not an app setting: the pepper only lets Homebox hash the keys it makes. It must be 32 bytes or more.
  await docker(
    "run", "-d", "--name", name, "--tmpfs", "/data", "-p", "127.0.0.1::7745",
    "-e", `HBOX_AUTH_API_KEY_PEPPER=${randomBytes(32).toString("hex")}`, REAL_HOMEBOX_IMAGE,
  );
  const stop = async () => void (await docker("rm", "-f", name).catch(() => {}));
  try {
    const mapped = (await docker("port", name, "7745/tcp")).stdout.trim().split("\n")[0];
    const url = `http://127.0.0.1:${mapped.slice(mapped.lastIndexOf(":") + 1)}`;
    const deadline = Date.now() + 60_000;
    for (;;) {
      try {
        if ((await fetch(`${url}/api/v1/status`)).ok) break;
      } catch {
        // not up yet
      }
      if (Date.now() > deadline) throw new Error("Homebox did not start in 60 s");
      await new Promise((r) => setTimeout(r, 300));
    }
    const person = async (who: string): Promise<RealPerson> => {
      const email = `${who.toLowerCase()}-${randomBytes(3).toString("hex")}@example.com`;
      const password = `Passw0rd-${randomBytes(6).toString("hex")}`;
      await call(url, "POST", "/users/register", { json: { name: who, email, password } });
      const login = (await call(url, "POST", "/users/login", { form: { username: email, password } })) as { token: string };
      const groups = (await call(url, "GET", "/groups/all", { bearer: login.token })) as { id: string }[];
      const made = (await call(url, "POST", "/users/self/api-keys", { bearer: login.token, json: { name: "whatsit-e2e" } })) as { id: string; token: string };
      return { email, password, key: made.token, keyId: made.id, collectionId: groups[0].id, bearer: login.token };
    };
    const a = await person("Ann");
    const b = await person("Bob");
    return {
      url,
      a,
      b,
      newPerson: person,
      newKey: async (who) => {
        const made = (await call(url, "POST", "/users/self/api-keys", { bearer: who.bearer, json: { name: "whatsit-e2e-extra" } })) as { id: string; token: string };
        return { ...who, key: made.token, keyId: made.id };
      },
      deleteKey: async (who) => {
        const r = await fetch(`${url}/api/v1/users/self/api-keys/${who.keyId}`, { method: "DELETE", headers: { authorization: who.bearer } });
        if (!r.ok) throw new Error(`Homebox did not delete the key: ${r.status}`);
      },
      logs: async () => {
        const out = await docker("logs", name);
        return out.stdout + out.stderr;
      },
      stop,
    };
  } catch (e) {
    await stop();
    throw e;
  }
}
