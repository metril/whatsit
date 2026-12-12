import { useState } from "react";

export type ActionState =
  | { status: "idle" }
  | { status: "busy" }
  | { status: "done" }
  | { status: "error"; message: string };

/**
 * Runs an async action and tracks it. Used instead of useMutation so that what was
 * typed (keys, tokens) is never retained in a shared cache.
 */
export function useAction() {
  const [state, setState] = useState<ActionState>({ status: "idle" });
  async function run<T>(fn: () => Promise<T>): Promise<{ value: T } | undefined> {
    setState({ status: "busy" });
    try {
      const value = await fn();
      setState({ status: "done" });
      return { value };
    } catch (e) {
      setState({ status: "error", message: e instanceof Error ? e.message : "Something went wrong." });
      return undefined;
    }
  }
  return { state, run, reset: () => setState({ status: "idle" }) };
}
