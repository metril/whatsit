import { QueryClient, useQuery } from "@tanstack/react-query";
import { api, ApiError, hooks } from "./client.ts";
import type { Draft, DraftsOut } from "./types.ts";

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      // Failures are shown with a Retry button instead of being retried silently, and
      // "offline" must be tried rather than paused forever.
      queries: { retry: false, refetchOnWindowFocus: false, networkMode: "always" },
      mutations: { networkMode: "always" },
    },
  });
  // After a 401 the server decides what comes next (sign-in, or setup before sign-in exists).
  hooks.onUnauthorized = () => {
    client.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
    void client.resetQueries({ queryKey: ["me"] });
  };
  return client;
}

export const useMe = () => useQuery({ queryKey: ["me"], queryFn: api.me });
export const useConnections = () => useQuery({ queryKey: ["connections"], queryFn: api.connections });
export const useSettings = (enabled = true) => useQuery({ queryKey: ["settings"], queryFn: api.settings, enabled });
export const usePrices = () => useQuery({ queryKey: ["prices"], queryFn: api.prices });
export const useUsage = () => useQuery({ queryKey: ["usage"], queryFn: api.usage });
export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: api.health });
export const useCollections = () => useQuery({ queryKey: ["collections"], queryFn: api.collections });
export const usePlaces = (collectionId: string) =>
  useQuery({ queryKey: ["places", collectionId], queryFn: () => api.places(collectionId) });
/** How often an open session is read again while it is unfinished and the page is shown. Tests shorten it. */
export const sheetPoll = { ms: 3000 };
/** How long a removed photo can be brought back. Tests shorten it. */
export const undoWindow = { ms: 10_000 };
export const useSession = (sessionId: string) =>
  useQuery({
    queryKey: ["session", sessionId],
    queryFn: () => api.session(sessionId),
    // The desktop fills up while the phone shoots; nothing is asked of the server for a page nobody can see.
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && e.status === 404) return false; // someone else's sheet: asking again won't change it
      return q.state.data?.finished ? false : sheetPoll.ms;
    },
    refetchIntervalInBackground: false,
  });

/** Results are still on their way: a group is waiting, reading or held. */
export const resultsPending = (d: DraftsOut | undefined) =>
  Object.values(d?.groups ?? {}).some((g) => g.state === "waiting" || g.state === "reading" || g.state === "paused") ||
  (d?.drafts ?? []).some((x) => x.state === "approved" || x.state === "saving"); // saving goes on after the person leaves it alone

/** Puts an answer from the server into the list at once, so nothing waits for the next poll. */
export function putDraft(client: QueryClient, sessionId: string, made: Draft) {
  client.setQueryData<DraftsOut>(["drafts", sessionId], (old) => (old ? { ...old, drafts: old.drafts.map((d) => (d.id === made.id ? made : d)) } : old));
}
/** The collection's tags, for the tag picker. */
export const useSessionTags = (sessionId: string, enabled: boolean) =>
  useQuery({ queryKey: ["session-tags", sessionId], queryFn: () => api.sessionTags(sessionId), enabled, staleTime: 60_000 });
/**
 * What the AI found, a request of its own: photos never wait for it and it never waits for photos.
 * It goes on while the session is open or a group is still being read, even after the session is finished.
 * `lenient`: the session may not be on the server yet (the shoot screen), so a 404 is tried again.
 * `quiet`: a refusal never changes sign-in state, and it is never retried (the shoot screen).
 */
export const useDrafts = (sessionId: string, opts: { finished?: boolean; enabled?: boolean; lenient?: boolean; quiet?: boolean } = {}) =>
  useQuery({
    queryKey: ["drafts", sessionId],
    queryFn: () => api.drafts(sessionId, opts.quiet),
    enabled: opts.enabled ?? true,
    retry: false,
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && (e.status === 401 || (e.status === 404 && !opts.lenient))) return false;
      return opts.finished && q.state.data && !resultsPending(q.state.data) ? false : sheetPoll.ms;
    },
    refetchIntervalInBackground: false,
  });
/** Whether AI is on and what holds it; read again while results are pending. */
export const useAiStatus = (poll = false) =>
  useQuery({ queryKey: ["ai-status"], queryFn: api.aiStatus, refetchInterval: poll ? sheetPoll.ms : false, refetchIntervalInBackground: false });
