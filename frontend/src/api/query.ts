import { QueryClient, useQuery } from "@tanstack/react-query";
import { api, hooks } from "./client.ts";
import type { Me } from "./types.ts";

export const signedOut: Me = { state: "signed_out", user: null };

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    // Failures are shown with a Retry button instead of being retried silently.
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
  hooks.onUnauthorized = () => client.setQueryData(["me"], signedOut);
  return client;
}

export const useMe = () => useQuery({ queryKey: ["me"], queryFn: api.me });
export const useConnections = () => useQuery({ queryKey: ["connections"], queryFn: api.connections });
export const useSettings = (enabled = true) => useQuery({ queryKey: ["settings"], queryFn: api.settings, enabled });
export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: api.health });
