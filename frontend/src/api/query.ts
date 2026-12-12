import { QueryClient, useQuery } from "@tanstack/react-query";
import { api, ApiError, hooks } from "./client.ts";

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
