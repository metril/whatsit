import { QueryClient, useQuery } from "@tanstack/react-query";
import { api, hooks } from "./client.ts";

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
export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: api.health });
export const useCollections = () => useQuery({ queryKey: ["collections"], queryFn: api.collections });
export const usePlaces = (collectionId: string) =>
  useQuery({ queryKey: ["places", collectionId], queryFn: () => api.places(collectionId) });
