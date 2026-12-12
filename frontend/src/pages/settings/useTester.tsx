import { useState } from "react";
import type { TestResult } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Notice } from "../../components/Notice.tsx";
import { useAction } from "../../lib/useAction.ts";

/** A Test button and its result message. Tests what is saved, so it is off while there are unsaved changes. */
export function useTester(run: () => Promise<TestResult>, disabled: boolean, onResult?: (r: TestResult) => void) {
  const { state, run: go } = useAction();
  const [result, setResult] = useState<TestResult | null>(null);
  const button = (
    <Button
      busy={state.status === "busy"}
      disabled={disabled}
      title={disabled ? "Save your changes to test them." : undefined}
      onClick={async () => {
        setResult(null);
        const done = await go(run);
        if (!done) return;
        setResult(done.value);
        onResult?.(done.value);
      }}
    >
      {state.status === "busy" ? "Testing…" : "Test"}
    </Button>
  );
  const notice =
    state.status === "error" ? (
      <Notice tone="error">{state.message}</Notice>
    ) : result ? (
      <Notice tone={result.ok ? "ok" : "error"}>{result.message}</Notice>
    ) : null;
  return { button, notice };
}
