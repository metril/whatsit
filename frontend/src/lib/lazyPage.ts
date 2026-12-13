import { lazy } from "react";
import type { ComponentType } from "react";
import { clearReloadGuard } from "./reload.ts";

/** A page loaded on demand. Once it has arrived, the one-time auto reload is available again. */
export function lazyPage<K extends string>(load: () => Promise<Record<K, ComponentType<never>>>, name: K) {
  return lazy(async () => {
    const m = await load();
    // When a failed file is held back for a reload, the import comes back empty: that is not a page that loaded.
    if (!m?.[name]) throw new Error("The page did not load.");
    clearReloadGuard();
    return { default: m[name] as ComponentType<Record<string, unknown>> };
  });
}
