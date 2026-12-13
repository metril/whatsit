import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { promisify } from "node:util";

const run = promisify(execFile);
const docker = (...args: string[]) => run("docker", args, { maxBuffer: 16 * 1024 * 1024 });

/** Paperless-ngx 3.6.0 and the Redis it needs, pinned by digest, so what these tests learn about them cannot change under them. */
export const REAL_PAPERLESS_IMAGE = "ghcr.io/paperless-ngx/paperless-ngx@sha256:1b19c2776eac9188d3ce2dde9795ef97260c190ba8ad5abf77a3f8a74e2125d0";
export const REAL_REDIS_IMAGE = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe";

const VERSION = "application/json; version=10";
/** What a person who only reads and files documents is allowed: never a superuser, who would see everyone's. `view_uisettings` is what lets a token say whose it is. */
const PERMISSIONS = ["view_document", "add_document", "view_tag", "view_documenttype", "view_correspondent", "view_uisettings"];

export interface PaperlessPerson {
  username: string;
  token: string;
}

export interface RealPaperless {
  url: string;
  a: PaperlessPerson;
  b: PaperlessPerson;
  /** One call to the API as a person, or as the admin when no token is given. */
  call: (method: string, path: string, init?: { token?: string; json?: unknown; form?: FormData }) => Promise<{ status: number; json: any; headers: Headers; bytes: Buffer }>;
  /** Makes a tag, a document type or a correspondent as the admin; returns its id. */
  make: (kind: "tags" | "document_types" | "correspondents", name: string) => Promise<number>;
  /** Uploads a generated text PDF as the person and waits until Paperless has filed it; returns the document id. */
  upload: (who: PaperlessPerson, title: string, lines: string[], fields?: { tags?: number[]; type?: number; correspondent?: number }) => Promise<number>;
  stop: () => Promise<void>;
}

const esc = (s: string) => s.replace(/[\\()]/g, "\\$&");

/** A one-page PDF with `lines` as real text, so Paperless reads it without OCR. */
export function textPdf(lines: string[]): Buffer {
  const stream = `BT /F1 12 Tf 14 TL 50 760 Td ${lines.map((l) => `(${esc(l)}) Tj T*`).join(" ")} ET`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let out = "%PDF-1.4\n";
  const at: number[] = [];
  objects.forEach((o, i) => {
    at.push(out.length);
    out += `${i + 1} 0 obj\n${o}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, "0")} 00000 n \n`).join("")}`;
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}

export async function startRealPaperless(): Promise<RealPaperless> {
  const id = randomBytes(5).toString("hex");
  const network = `whatsit-pl-${id}`;
  const redis = `whatsit-pl-redis-${id}`;
  const paperless = `whatsit-pl-app-${id}`;
  const admin = { username: "admin", password: `Passw0rd-${randomBytes(6).toString("hex")}` };
  const stop = async () => {
    await docker("rm", "-f", "-v", paperless).catch(() => {});
    await docker("rm", "-f", "-v", redis).catch(() => {});
    await docker("network", "rm", network).catch(() => {});
  };
  try {
    await docker("network", "create", network);
    await docker("run", "-d", "--name", redis, "--network", network, "--network-alias", "broker", REAL_REDIS_IMAGE);
    await docker(
      "run", "-d", "--name", paperless, "--network", network, "-p", "127.0.0.1::8000",
      "-e", "PAPERLESS_REDIS=redis://broker:6379",
      "-e", `PAPERLESS_SECRET_KEY=${randomBytes(32).toString("hex")}`,
      "-e", `PAPERLESS_ADMIN_USER=${admin.username}`, "-e", `PAPERLESS_ADMIN_PASSWORD=${admin.password}`,
      "-e", "PAPERLESS_WEBSERVER_WORKERS=1", "-e", "PAPERLESS_TASK_WORKERS=1", "-e", "PAPERLESS_ENABLE_NLTK=false",
      REAL_PAPERLESS_IMAGE,
    );
    const mapped = (await docker("port", paperless, "8000/tcp")).stdout.trim().split("\n")[0];
    const url = `http://127.0.0.1:${mapped.slice(mapped.lastIndexOf(":") + 1)}`;

    const call: RealPaperless["call"] = async (method, path, init = {}) => {
      const headers: Record<string, string> = { accept: VERSION };
      if (init.token) headers.authorization = `Token ${init.token}`;
      else headers.authorization = `Basic ${Buffer.from(`${admin.username}:${admin.password}`).toString("base64")}`;
      let body: string | FormData | undefined;
      if (init.json !== undefined) {
        headers["content-type"] = "application/json";
        body = JSON.stringify(init.json);
      } else if (init.form) body = init.form;
      const res = await fetch(`${url}${path}`, { method, headers, body, redirect: "manual" });
      const bytes = Buffer.from(await res.arrayBuffer());
      let json: any;
      try {
        json = JSON.parse(bytes.toString("utf8"));
      } catch {
        json = undefined;
      }
      return { status: res.status, json, headers: res.headers, bytes };
    };
    const ok = async (r: ReturnType<RealPaperless["call"]>, what: string) => {
      const got = await r;
      if (got.status >= 300) throw new Error(`Paperless ${what} answered ${got.status}: ${got.bytes.toString("utf8").slice(0, 200)}`);
      return got;
    };

    const deadline = Date.now() + 240_000;
    for (;;) {
      try {
        if ((await call("GET", "/api/ui_settings/")).status === 200) break;
      } catch {
        // not up yet
      }
      if (Date.now() > deadline) throw new Error("Paperless did not start in 240 s");
      await new Promise((r) => setTimeout(r, 1000));
    }

    const person = async (username: string): Promise<PaperlessPerson> => {
      const password = `Passw0rd-${randomBytes(6).toString("hex")}`;
      await ok(call("POST", "/api/users/", { json: { username, password, is_superuser: false, is_staff: false, groups: [], user_permissions: PERMISSIONS } }), `making ${username}`);
      const got = await ok(call("POST", "/api/token/", { json: { username, password } }), `a token for ${username}`);
      return { username, token: got.json.token };
    };
    const a = await person("ann");
    const b = await person("bob");

    return {
      url,
      a,
      b,
      call,
      make: async (kind, name) => (await ok(call("POST", `/api/${kind}/`, { json: { name, owner: null } }), `making ${kind}`)).json.id,
      upload: async (who, title, lines, fields = {}) => {
        const form = new FormData();
        form.set("document", new Blob([new Uint8Array(textPdf(lines))], { type: "application/pdf" }), `${title}.pdf`);
        form.set("title", title);
        for (const t of fields.tags ?? []) form.append("tags", String(t));
        if (fields.type) form.set("document_type", String(fields.type));
        if (fields.correspondent) form.set("correspondent", String(fields.correspondent));
        const queued = await ok(call("POST", "/api/documents/post_document/", { token: who.token, form }), "an upload");
        const task = String(queued.json);
        const until = Date.now() + 120_000;
        for (;;) {
          const rows = (await call("GET", `/api/tasks/?task_id=${encodeURIComponent(task)}`)).json;
          const row = Array.isArray(rows) ? rows[0] : rows?.results?.[0];
          if (row?.status === "success") return Number(row.related_document_ids?.[0] ?? row.result_data?.document_id);
          if (row?.status === "failure") throw new Error(`Paperless failed to file ${title}: ${JSON.stringify(row).slice(0, 300)}`);
          if (Date.now() > until) throw new Error(`Paperless did not file ${title} in 120 s: ${JSON.stringify(rows).slice(0, 500)}`);
          await new Promise((r) => setTimeout(r, 1000));
        }
      },
      stop,
    };
  } catch (e) {
    await stop();
    throw e;
  }
}
