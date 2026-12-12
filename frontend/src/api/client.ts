import type {
  CollectionList,
  Connections,
  ConnService,
  Health,
  Me,
  OidcIn,
  Place,
  PlaceIn,
  Settings,
  SettingsIn,
  TestResult,
  TestService,
} from "./types.ts";

/** status 0 means the server could not be reached at all. */
export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "offline", "The server can't be reached.");
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  let data: unknown;
  let parsed = true;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    parsed = false;
  }
  // A wrong setup code is a 401 too, and so is the state read itself: reacting to that one by reading
  // the state again would loop forever (for example behind a proxy whose sign-in has expired).
  if (res.status === 401 && path !== "/auth/setup" && path !== "/auth/me") hooks.onUnauthorized();
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string } } | undefined)?.error;
    throw new ApiError(
      res.status,
      err?.code ?? "error",
      err?.message ?? (res.status >= 500 ? "The server had a problem. Try again." : "Something went wrong."),
    );
  }
  // A proxy sign-in page or similar can answer 200 with something that is not our JSON.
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
  testService: (service: TestService) => request<TestResult>("POST", `/settings/test/${enc(service)}`),
  connections: () => request<Connections>("GET", "/me/connections"),
  connect: (service: ConnService, token: string) =>
    request<TestResult>("PUT", `/me/connections/${enc(service)}`, { token }),
  disconnect: (service: ConnService) => request<void>("DELETE", `/me/connections/${enc(service)}`),
  collections: () => request<CollectionList>("GET", "/collections"),
  places: (collectionId: string) => request<Place[]>("GET", `/collections/${enc(collectionId)}/places`),
  createPlace: (collectionId: string, body: PlaceIn) =>
    request<Place>("POST", `/collections/${enc(collectionId)}/places`, body),
};

export function loginUrl(next: string): string {
  return `/api/v1/auth/login?next=${enc(next)}`;
}

/** Set by the app: called on a 401 from any call except the setup code and the state read, so every screen reacts the same way. */
export const hooks = { onUnauthorized: () => {} };
