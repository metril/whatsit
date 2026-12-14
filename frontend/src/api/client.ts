import type {
  AiStatus,
  CollectionList,
  Connections,
  ConnService,
  DocChoices,
  DocChoicesIn,
  DocField,
  DocList,
  DocReceipt,
  Draft,
  DraftEdit,
  DraftsOut,
  Found,
  Group,
  Label,
  LabelsOut,
  GroupIn,
  Health,
  ItemHit,
  Me,
  MergeIn,
  OidcIn,
  Print,
  CustomField,
  PromptName,
  PromptVersion,
  PromptView,
  TryIn,
  TryOut,
  PriceIn,
  PriceList,
  Place,
  PlaceIn,
  Receipt,
  Scan,
  Session,
  SessionSummary,
  Settings,
  SureOut,
  TargetIn,
  SettingsIn,
  Tag,
  Tape,
  TestResult,
  TestService,
  AiMode,
  Chat,
  ChatMessage,
  ChatSummary,
  MessageIn,
  Tidy,
  TidyApproveIn,
  TidyIn,
  TidyItem,
  TidyPreview,
  TidyPreviewIn,
  UndoChange,
  Usage,
} from "./types.ts";

/** status 0 means the server could not be reached at all. */
export class ApiError extends Error {
  status: number;
  code: string;
  /** What changed, when an undo was refused with `item_changed`. */
  changes?: UndoChange[];
  constructor(status: number, code: string, message: string, changes?: UndoChange[]) {
    super(message);
    this.status = status;
    this.code = code;
    this.changes = changes;
  }
}

interface Options {
  /** A 401 here is the caller's to handle: it does not send the whole app to the sign-in screen. */
  quiet?: boolean;
  signal?: AbortSignal;
  /** Raw bytes instead of JSON. */
  raw?: { bytes: ArrayBuffer; type: string };
  /** The person these bytes belong to; the server can refuse the call if someone else is signed in. */
  as?: number;
  /** Gives up when there is no answer in this long. The caller's own abort still works. */
  timeoutMs?: number;
  /** Do not follow redirects: a sign-in page somewhere else is a 401 here, not "can't reach the server". */
  manual?: boolean;
}

/** How long an upload call may stay silent. A photo gets more time the bigger it is. Tests shorten these. */
export const limits = { quickMs: 20_000, photoBaseMs: 30_000, bytesPerS: 64 * 1024 };
const photoMs = (bytes: number) => limits.photoBaseMs + Math.ceil((bytes / limits.bytesPerS) * 1000);
/** Each photo that timed out gets twice the time on its next try, so a slow link gets there in the end. Forgotten on success. */
const slow = new Map<string, number>();
const MAX_GROWTH = 8;

async function request<T>(method: string, path: string, body?: unknown, opts: Options = {}): Promise<T> {
  let res: Response;
  const headers: Record<string, string> = {};
  if (opts.raw) headers["Content-Type"] = opts.raw.type || "application/octet-stream";
  else if (body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.as !== undefined) headers["X-Whatsit-User"] = String(opts.as);
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let signal = opts.signal;
  let unlink = () => {};
  if (opts.timeoutMs) {
    const ctl = new AbortController(); // the caller's abort and the timer both end the same fetch
    signal = ctl.signal;
    timer = setTimeout(() => {
      timedOut = true;
      ctl.abort();
    }, opts.timeoutMs);
    const caller = opts.signal;
    if (caller) {
      if (caller.aborted) ctl.abort();
      else {
        const onAbort = () => ctl.abort();
        caller.addEventListener("abort", onAbort, { once: true });
        unlink = () => caller.removeEventListener("abort", onAbort);
      }
    }
  }
  let text: string;
  try {
    res = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      headers: Object.keys(headers).length ? headers : undefined,
      body: opts.raw ? opts.raw.bytes : body === undefined ? undefined : JSON.stringify(body),
      signal,
      redirect: opts.manual ? "manual" : undefined,
    });
    if (opts.manual && (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400))) {
      throw new ApiError(401, "redirected", "Sign in again."); // sent to a sign-in page, here or elsewhere
    }
    if (res.status === 204) return undefined as T;
    text = await res.text(); // the timer covers the answer's body too
  } catch (e) {
    if (e instanceof ApiError) throw e;
    // Not `instanceof DOMException`: the error can come from another realm (and does, in tests).
    if (timedOut && !opts.signal?.aborted) throw new ApiError(0, "timeout", "The server didn't answer in time.");
    if ((e as { name?: string } | null)?.name === "AbortError") throw new ApiError(0, "aborted", "Stopped.");
    throw new ApiError(0, "offline", "The server can't be reached.");
  } finally {
    clearTimeout(timer);
    unlink();
  }
  let data: unknown;
  let parsed = true;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    parsed = false;
  }
  // A wrong setup code is a 401 too, and so is the state read itself: reacting to that one by reading
  // the state again would loop forever (for example behind a proxy whose sign-in has expired).
  if (res.status === 401 && !opts.quiet && path !== "/auth/setup" && path !== "/auth/me") hooks.onUnauthorized();
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; changes?: UndoChange[] } } | undefined)?.error;
    throw new ApiError(
      res.status,
      err?.code ?? "error",
      err?.message ?? (res.status >= 500 ? "The server had a problem. Try again." : "Something went wrong."),
      Array.isArray(err?.changes) ? err.changes : undefined,
    );
  }
  // A proxy sign-in page or similar can answer 200 with something that is not our JSON.
  if (res.status === 202 && text === "") return undefined as T; // accepted, nothing to say
  if (!parsed || data === undefined) throw new ApiError(res.status, "bad_response", "The server sent something unexpected. Try again.");
  return data as T;
}

const enc = encodeURIComponent;

export const api = {
  health: () => request<Health>("GET", "/health"),
  me: () => request<Me>("GET", "/auth/me"),
  setup: (code: string) => request<Me>("POST", "/auth/setup", { code }),
  logout: () => request<void>("POST", "/auth/logout"),
  oidcTest: (body: OidcIn) => request<{ authorize_url: string }>("POST", "/auth/oidc-test", body),
  settings: () => request<Settings>("GET", "/settings"),
  saveSettings: (changes: SettingsIn) => request<Settings>("PUT", "/settings", changes),
  prices: () => request<PriceList>("GET", "/settings/prices"),
  savePrice: (body: PriceIn) => request<PriceList>("PUT", "/settings/prices", body),
  prompts: () => request<PromptView[]>("GET", "/settings/prompts"),
  promptHistory: (name: PromptName) => request<PromptVersion[]>("GET", `/settings/prompts/${enc(name)}/history`),
  savePrompt: (name: PromptName, text: string, version: number) => request<PromptView>("PUT", `/settings/prompts/${enc(name)}`, { text, version }),
  resetPrompt: (name: PromptName, version: number) => request<PromptView>("POST", `/settings/prompts/${enc(name)}/reset`, { version }),
  keepPrompt: (name: PromptName, version: number) => request<PromptView>("POST", `/settings/prompts/${enc(name)}/keep`, { version }),
  restorePrompt: (name: PromptName, id: number, version: number) => request<PromptView>("POST", `/settings/prompts/${enc(name)}/restore/${id}`, { version }),
  tryPrompt: (name: PromptName, body: TryIn, signal?: AbortSignal) =>
    request<TryOut>("POST", `/settings/prompts/${enc(name)}/try`, body, { signal, timeoutMs: 100_000 }),
  promptItems: (collectionId: string, q: string, signal?: AbortSignal) =>
    request<ItemHit[]>("GET", `/settings/prompts/items?collection_id=${enc(collectionId)}&q=${enc(q)}`, undefined, { signal }),
  customFields: () => request<CustomField[]>("GET", "/custom-fields"),
  usage: () => request<Usage>("GET", "/settings/usage"),
  testService: (service: TestService) => request<TestResult>("POST", `/settings/test/${enc(service)}`),
  connections: () => request<Connections>("GET", "/me/connections"),
  connect: (service: ConnService, token: string) =>
    request<TestResult>("PUT", `/me/connections/${enc(service)}`, { token }),
  disconnect: (service: ConnService) => request<void>("DELETE", `/me/connections/${enc(service)}`),
  collections: () => request<CollectionList>("GET", "/collections"),
  places: (collectionId: string) => request<Place[]>("GET", `/collections/${enc(collectionId)}/places`),
  createPlace: (collectionId: string, body: PlaceIn) =>
    request<Place>("POST", `/collections/${enc(collectionId)}/places`, body),
  sessions: (collectionId: string) => request<SessionSummary[]>("GET", `/sessions?collection=${enc(collectionId)}`),
  session: (sid: string) => request<Session>("GET", `/sessions/${enc(sid)}`),
  finishSession: (sid: string, finished: boolean) => request<Session>("PATCH", `/sessions/${enc(sid)}`, { finished }),
  moveGroup: (sid: string, gid: string, body: GroupIn) => request<Group>("PATCH", `/sessions/${enc(sid)}/groups/${enc(gid)}`, body),
  deleteSession: (sid: string) => request<void>("DELETE", `/sessions/${enc(sid)}`),
  removePhoto: (pid: string) => request<void>("DELETE", `/photos/${enc(pid)}`),
  restorePhoto: (pid: string) => request<void>("POST", `/photos/${enc(pid)}/restore`),
  aiStatus: () => request<AiStatus>("GET", "/ai/status"),
  drafts: (sid: string, quiet = false) => request<DraftsOut>("GET", `/sessions/${enc(sid)}/drafts`, undefined, { quiet }),
  recogniseGroup: (gid: string) => request<void>("POST", `/groups/${enc(gid)}/recognise`),
  recogniseSession: (sid: string) => request<void>("POST", `/sessions/${enc(sid)}/recognise`),
  editDraft: (id: string, body: DraftEdit) => request<Draft>("PATCH", `/drafts/${enc(id)}`, body),
  approve: (id: string, revision: number) => request<Draft>("POST", `/drafts/${enc(id)}/approve`, { revision }),
  skip: (id: string, revision: number) => request<Draft>("POST", `/drafts/${enc(id)}/skip`, { revision }),
  reopen: (id: string, revision: number) => request<Draft>("POST", `/drafts/${enc(id)}/reopen`, { revision }),
  approveSure: (sid: string) => request<SureOut>("POST", `/sessions/${enc(sid)}/approve-sure`),
  setTarget: (id: string, body: TargetIn) => request<Draft>("POST", `/drafts/${enc(id)}/target`, body),
  findItems: (sid: string, q: string, signal?: AbortSignal) => request<ItemHit[]>("GET", `/sessions/${enc(sid)}/items?q=${enc(q)}`, undefined, { signal }),
  saveSession: (sid: string) => request<{ queued: number }>("POST", `/sessions/${enc(sid)}/save`),
  sessionTags: (sid: string) => request<Tag[]>("GET", `/sessions/${enc(sid)}/tags`),
  correct: (id: string, revision: number, words: string) => request<Draft>("POST", `/drafts/${enc(id)}/correct`, { revision, words }),
  merge: (sid: string, body: MergeIn) => request<Draft>("POST", `/sessions/${enc(sid)}/merge`, body),
  split: (id: string, revision: number) => request<Draft>("POST", `/drafts/${enc(id)}/split`, { revision }),
  setAutoSave: (sid: string, on: boolean) => request<Session>("PUT", `/sessions/${enc(sid)}/auto-save`, { on }),
  setAiMode: (sid: string, mode: AiMode) => request<Session>("PUT", `/sessions/${enc(sid)}/ai-mode`, { mode }),
  undo: (id: string, revision: number, anyway = false) => request<Draft>("POST", `/drafts/${enc(id)}/undo`, anyway ? { revision, anyway } : { revision }),
  scan: async (cid: string, blob: Blob) =>
    request<Scan>("POST", `/collections/${enc(cid)}/scan`, undefined, { raw: { bytes: await blob.arrayBuffer(), type: blob.type || "image/jpeg" }, timeoutMs: limits.photoBaseMs }),
  find: async (cid: string, blob: Blob, signal?: AbortSignal) =>
    request<Found>("POST", `/collections/${enc(cid)}/find`, undefined, { raw: { bytes: await blob.arrayBuffer(), type: blob.type || "image/jpeg" }, timeoutMs: 95_000, signal }),
  labels: (sid: string) => request<LabelsOut>("GET", `/sessions/${enc(sid)}/labels`),
  makeLabels: (sid: string) => request<LabelsOut>("POST", `/sessions/${enc(sid)}/labels`),
  adjustLabel: (id: string, revision: number, words: string) => request<Label>("POST", `/labels/${enc(id)}/adjust`, { revision, words }),
  retryLabel: (id: string, revision: number) => request<Label>("POST", `/labels/${enc(id)}/retry`, { revision }),
  pickLabel: (id: string, revision: number, on: boolean) => request<Label>("PUT", `/labels/${enc(id)}/pick`, { revision, on }),
  print: (sid: string, requestId: string) => request<Print>("POST", `/sessions/${enc(sid)}/prints`, { request_id: requestId }),
  documentChoices: () => request<DocChoices>("GET", "/documents/choices"),
  setDocumentChoices: (body: DocChoicesIn) => request<DocChoices>("PUT", "/documents/choices", body),
  checkDocuments: () => request<{ checking: boolean }>("POST", "/documents/check"),
  receipts: () => request<DocList>("GET", "/documents"),
  receipt: (id: string) => request<DocReceipt>("GET", `/documents/${enc(id)}`),
  receiptItems: (id: string, q: string, signal?: AbortSignal) => request<ItemHit[]>("GET", `/documents/${enc(id)}/items?q=${enc(q)}`, undefined, { signal }),
  setLine: (id: string, lineId: string, body: { revision: number; item_id: string | null; replace: DocField[] }) =>
    request<DocReceipt>("PUT", `/documents/${enc(id)}/lines/${enc(lineId)}`, body),
  approveReceipt: (id: string, revision: number, requestId: string) =>
    request<DocReceipt>("POST", `/documents/${enc(id)}/approve`, { revision, request_id: requestId }),
  dismissReceipt: (id: string, revision: number) => request<DocReceipt>("POST", `/documents/${enc(id)}/dismiss`, { revision }),
  retryReceipt: (id: string) => request<DocReceipt>("POST", `/documents/${enc(id)}/retry`),
  printStatus: (id: string) => request<Print>("GET", `/prints/${enc(id)}`),
  tapes: () => request<Tape[]>("GET", "/labelmaker/tapes"),
  tidyPreview: (cid: string, body: TidyPreviewIn) => request<TidyPreview>("POST", `/collections/${enc(cid)}/tidy/preview`, body),
  startTidy: (cid: string, body: TidyIn) => request<Tidy>("POST", `/collections/${enc(cid)}/tidy`, body),
  tidies: (cid: string) => request<Tidy[]>("GET", `/collections/${enc(cid)}/tidies`),
  tidy: (id: string) => request<Tidy>("GET", `/tidies/${enc(id)}`),
  /** Read fresh from Homebox: only this one knows what changed there and where the item is now. */
  tidyItem: (id: string, iid: string) => request<TidyItem>("GET", `/tidies/${enc(id)}/items/${enc(iid)}`),
  approveTidyItem: (id: string, iid: string, body: TidyApproveIn) => request<TidyItem>("POST", `/tidies/${enc(id)}/items/${enc(iid)}/approve`, body),
  /** For later: the server saves what it calls sure on every ready item. No button uses it; the page only ticks. */
  approveTidySure: (id: string) => request<{ approved: number; left: number }>("POST", `/tidies/${enc(id)}/approve-sure`),
  undoTidyItem: (id: string, iid: string, revision: number, anyway = false) =>
    request<TidyItem>("POST", `/tidies/${enc(id)}/items/${enc(iid)}/undo`, anyway ? { revision, anyway } : { revision }),
  /** Records a save whose reply was lost, if Homebox holds it. Only reads; never writes. */
  confirmTidyItem: (id: string, iid: string, revision: number) => request<TidyItem>("POST", `/tidies/${enc(id)}/items/${enc(iid)}/confirm`, { revision }),
  tidyAgain: (id: string, iid: string, revision: number) => request<TidyItem>("POST", `/tidies/${enc(id)}/items/${enc(iid)}/again`, { revision }),
  dismissTidyItem: (id: string, iid: string, revision: number) => request<TidyItem>("POST", `/tidies/${enc(id)}/items/${enc(iid)}/dismiss`, { revision }),
  chats: (cid: string) => request<ChatSummary[]>("GET", `/collections/${enc(cid)}/chats`),
  startChat: (cid: string) => request<Chat>("POST", `/collections/${enc(cid)}/chats`),
  chat: (id: string) => request<Chat>("GET", `/chats/${enc(id)}`),
  deleteChat: (id: string) => request<void>("DELETE", `/chats/${enc(id)}`),
  sendChat: (id: string, body: MessageIn) => request<ChatMessage>("POST", `/chats/${enc(id)}/messages`, body),
  handDraft: (gid: string, body: { name: string; quantity: number }) => request<Draft>("POST", `/groups/${enc(gid)}/drafts`, body),
};

/** Where a picture is served: only the re-encoded one, never the original. */
export const pictureUrl = (photoId: string, size: "thumb" | "view") => `/api/v1/photos/${enc(photoId)}/image?size=${size}`;

/** A label's picture; the revision keeps an old one from being shown after a new design. */
export const labelPreviewUrl = (id: string, revision: number) => `/api/v1/labels/${enc(id)}/preview?r=${revision}`;

/** What the phone's uploader sends. A 401 here never closes the camera, and every call says whose photos these are. */
export const upload = {
  who: (signal?: AbortSignal) => request<Me>("GET", "/auth/me", undefined, { signal, quiet: true, manual: true, timeoutMs: limits.quickMs }),
  session: (as: number, sid: string, collectionId: string, signal?: AbortSignal) =>
    request<unknown>("PUT", `/sessions/${enc(sid)}`, { collection_id: collectionId }, { as, signal, quiet: true, manual: true, timeoutMs: limits.quickMs }),
  group: (as: number, sid: string, gid: string, body: { place_id: string | null; place_path: string[] }, signal?: AbortSignal) =>
    request<unknown>("PUT", `/sessions/${enc(sid)}/groups/${enc(gid)}`, body, { as, signal, quiet: true, manual: true, timeoutMs: limits.quickMs }),
  photo: async (as: number, sid: string, pid: string, q: { group: string; takenAt: string; seq: number; replaces?: string }, bytes: ArrayBuffer, type: string, signal?: AbortSignal) => {
    const growth = slow.get(pid) ?? 1;
    try {
      const receipt = await request<Receipt>(
        "PUT",
        `/sessions/${enc(sid)}/photos/${enc(pid)}?group=${enc(q.group)}&taken_at=${enc(q.takenAt)}&seq=${q.seq}${q.replaces ? `&replaces=${enc(q.replaces)}` : ""}`,
        undefined,
        { as, signal, quiet: true, manual: true, timeoutMs: photoMs(bytes.byteLength) * growth, raw: { bytes, type } },
      );
      slow.delete(pid);
      return receipt;
    } catch (e) {
      if (e instanceof ApiError && e.code === "timeout") slow.set(pid, Math.min(MAX_GROWTH, growth * 2));
      else if (e instanceof ApiError && e.code !== "aborted") slow.delete(pid);
      throw e;
    }
  },
};

export function loginUrl(next: string): string {
  return `/api/v1/auth/login?next=${enc(next)}`;
}

/** Set by the app: called on a 401 from any call except the setup code and the state read, so every screen reacts the same way. */
export const hooks = { onUnauthorized: () => {} };

/** The thumbnail of a document; the server asks Paperless with the signed-in person's own token. */
export const docThumbUrl = (id: string) => `/api/v1/documents/${enc(id)}/thumb`;
