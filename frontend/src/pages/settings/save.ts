import { useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { api } from "../../api/client.ts";
import type { SettingsIn } from "../../api/types.ts";

// Saves go one after another per app, so an older answer can never overwrite a newer one in the cache.
const queues = new WeakMap<QueryClient, Promise<unknown>>();

/** Saves changes and puts the answer (which never holds secrets) into the cache. */
export function useSaveSettings() {
  const client = useQueryClient();
  return (changes: SettingsIn) => {
    const previous = queues.get(client) ?? Promise.resolve();
    const run = previous
      .catch(() => {})
      .then(async () => {
        const saved = await api.saveSettings(changes);
        // A read that started before this save must not land after it and bring the old values back.
        await client.cancelQueries({ queryKey: ["settings"] });
        client.setQueryData(["settings"], saved);
      });
    queues.set(client, run);
    return run;
  };
}

export const fieldWarning = {
  homebox_url: "Changing the Homebox address disconnects everyone from Homebox.",
  paperless_url: "Changing the Paperless address disconnects everyone from Paperless.",
  labelmaker_url: "Changing the label maker address removes its saved key.",
  compat_url: "Changing the OpenAI-compatible address removes its saved key.",
} as const;

/** Only when an address was already set and has changed. */
export function addressWarnings(
  saved: Partial<Record<keyof typeof fieldWarning, string | null>>,
  changes: SettingsIn,
): string[] {
  return (Object.keys(fieldWarning) as (keyof typeof fieldWarning)[])
    .filter((k) => k in changes && saved[k])
    .map((k) => fieldWarning[k]);
}
