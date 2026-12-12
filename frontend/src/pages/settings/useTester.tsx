import { useRef, useState } from "react";
import type { TestResult } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Notice } from "../../components/Notice.tsx";
import { useAction } from "../../lib/useAction.ts";

/**
 * A Test button and its result. A result belongs to the `scope` it was run for (service plus saved
 * settings), so it disappears when that changes and a late answer for an old scope is never shown.
 * `blocked` is the visible reason Test is off, if any.
 */
export function useTester(run: () => Promise<TestResult>, scope: string, blocked: string | null) {
  const { state, run: go } = useAction();
  const [result, setResult] = useState<{ scope: string; value: TestResult } | null>(null);
  const latest = useRef(scope);
  latest.current = scope;
  const current = result?.scope === scope ? result.value : null;
  const button = (
    <Button
      busy={state.status === "busy"}
      disabled={blocked !== null}
      onClick={async () => {
        const started = scope;
        setResult(null);
        const done = await go(run);
        // An answer for something that has since changed is dropped, not kept for later.
        if (done && latest.current === started) setResult({ scope: started, value: done.value });
      }}
    >
      {state.status === "busy" ? "Testing…" : "Test"}
    </Button>
  );
  const notice = blocked ? (
    <p className="hint">{blocked}</p>
  ) : state.status === "error" ? (
    <Notice tone="error">{state.message}</Notice>
  ) : current ? (
    <Notice tone={current.ok ? "ok" : "error"}>{current.message}</Notice>
  ) : null;
  return { button, notice, result: current };
}
