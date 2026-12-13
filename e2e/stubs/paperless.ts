import { json, listen } from "./listen.ts";
import type { Stub } from "./listen.ts";
import { picture } from "./pictures.ts";

/** The first person's token, and the name Paperless gives it. */
export const PAPERLESS_TOKEN = "paperless-token-for-tests";
export const PAPERLESS_ACCOUNT = "pavel";
/** A second person with a token of her own. */
export const PAPERLESS_TOKEN_B = "paperless-token-b-for-tests";
export const PAPERLESS_ACCOUNT_B = "petra";

export const TAG_RECEIPTS = { id: 11, name: "Receipts" };
export const TAG_MANUALS = { id: 12, name: "Manuals" };
export const TYPE_INVOICE = { id: 21, name: "Invoice" };
export const CORRESPONDENT = { id: 31, name: "Acme Store" };

const PEOPLE: Record<string, string> = { [PAPERLESS_TOKEN]: PAPERLESS_ACCOUNT, [PAPERLESS_TOKEN_B]: PAPERLESS_ACCOUNT_B };

export interface StubDoc {
  id: number;
  title: string;
  /** The person whose token may see it; nobody else does. */
  owner: string;
  created: string;
  modified: string;
  content: string;
  tags: number[];
  document_type: number | null;
  correspondent: number | null;
}

export interface PaperlessStub extends Stub {
  /** Every request's path (with its query), in order, and the account whose token made it. */
  seen: { path: string; account: string | null }[];
  docs: StubDoc[];
  /** A document that is private to `owner`, modified now. */
  add: (doc: Partial<StubDoc> & { title: string; owner: string; content: string }) => StubDoc;
  /** Requests for documents (`/api/documents/`), which none may be made while matching is off. */
  documentRequests: () => string[];
}

const NAMES: Record<string, { id: number; name: string }[]> = {
  tags: [TAG_RECEIPTS, TAG_MANUALS],
  document_types: [TYPE_INVOICE],
  correspondents: [CORRESPONDENT],
};

/** Paperless as whatsit sees it: who a token belongs to, the names it may choose from, and each person's own documents. */
export function startPaperless(): Promise<PaperlessStub> {
  const seen: PaperlessStub["seen"] = [];
  const docs: StubDoc[] = [];
  let next = 1;
  const paged = (rows: unknown[], url: URL) => {
    const size = Number(url.searchParams.get("page_size")) || 25;
    const page = Number(url.searchParams.get("page")) || 1;
    const slice = rows.slice((page - 1) * size, page * size);
    return { count: rows.length, next: page * size < rows.length ? "http://elsewhere.example.com/never-followed" : null, previous: null, results: slice };
  };
  const stub = listen((req, res, url) => {
    const token = /^Token (.+)$/.exec(req.headers.authorization ?? "")?.[1] ?? "";
    const account = PEOPLE[token] ?? null;
    seen.push({ path: url.pathname + url.search, account });
    if (!account) return json(res, 403, {});
    if (url.pathname === "/api/ui_settings/") return json(res, 200, { user: { username: account } });
    const names = /^\/api\/(tags|document_types|correspondents)\/$/.exec(url.pathname);
    if (names) {
      const ids = url.searchParams.get("id__in")?.split(",").map(Number);
      return json(res, 200, paged(NAMES[names[1]].filter((n) => !ids || ids.includes(n.id)), url));
    }
    const mine = docs.filter((d) => d.owner === account);
    if (url.pathname === "/api/documents/") {
      const list = (name: string) => url.searchParams.get(name)?.split(",").map(Number);
      const tagIds = list("tags__id__in");
      const typeIds = list("document_type__id__in");
      const since = url.searchParams.get("modified__gt");
      const hit = mine
        .filter((d) => (!tagIds || d.tags.some((t) => tagIds.includes(t))) && (!typeIds || (d.document_type !== null && typeIds.includes(d.document_type))))
        .filter((d) => !since || Date.parse(d.modified) > Date.parse(since))
        .sort((x, y) => Date.parse(x.modified) - Date.parse(y.modified) || x.id - y.id)
        .map(({ content: _c, owner: _o, ...row }) => row);
      return json(res, 200, paged(hit, url));
    }
    const one = /^\/api\/documents\/(\d+)\/(thumb\/)?$/.exec(url.pathname);
    const doc = one && mine.find((d) => d.id === Number(one[1]));
    if (one && !doc) return json(res, 404, { detail: "Not found." });
    if (doc && one?.[2]) {
      res.writeHead(200, { "content-type": "image/jpeg" });
      return void res.end(picture(doc.id));
    }
    if (doc) return json(res, 200, { ...doc, owner: undefined });
    json(res, 404, {});
  });
  return stub.then((s) => ({
    ...s,
    seen,
    docs,
    documentRequests: () => seen.filter((r) => r.path.startsWith("/api/documents/")).map((r) => r.path),
    add: (doc) => {
      const made: StubDoc = {
        id: next++,
        created: new Date().toISOString().slice(0, 10),
        modified: new Date().toISOString(),
        tags: [TAG_RECEIPTS.id],
        document_type: null,
        correspondent: CORRESPONDENT.id,
        ...doc,
      };
      docs.push(made);
      return made;
    },
  }));
}
