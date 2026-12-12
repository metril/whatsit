import { useRef, useState } from "react";

export type ActionState =
  | { status: "idle" }
  | { status: "busy" }
  | { status: "done" }
  | { status: "error"; message: string };

/**
 * Runs an async action and tracks it. Used instead of useMutation so that what was
 * typed (keys, tokens) is never retained in a shared cache. Each run has an id; reset()
 * and newer runs make older ones stale, and a stale settlement changes nothing.
 */
export function useAction() {
  const [state, setState] = useState<ActionState>({ status: "idle" });
  const current = useRef(0);
  async function run<T>(fn: () => Promise<T>): Promise<{ value: T } | undefined> {
    const mine = ++current.current;
    setState({ status: "busy" });
    try {
      const value = await fn();
      if (mine !== current.current) return undefined;
      setState({ status: "done" });
      return { value };
    } catch (e) {
      if (mine !== current.current) return undefined;
      setState({ status: "error", message: e instanceof Error ? e.message : "Something went wrong." });
      return undefined;
    }
  }
  function reset() {
    current.current += 1;
    setState({ status: "idle" });
  }
  return { state, run, reset };
}
