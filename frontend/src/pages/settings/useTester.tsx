import { useRef, useState } from "react";
import type { TestResult } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Notice } from "../../components/Notice.tsx";

type Run = { id: number; scope: string } & ({ status: "busy" } | { status: "done"; value: TestResult } | { status: "error"; message: string });

/**
 * A Test button and its outcome (busy, result or error). All of it belongs to the `scope` it was
 * run for (service plus saved settings plus a count of saves that touched them), so it disappears when
 * that changes, and an answer that arrives for an older scope is dropped. `blocked` is the visible
 * reason Test is off, if any.
 */
export function useTester(run: () => Promise<TestResult>, scope: string, blocked: string | null) {
  const [last, setLast] = useState<Run | null>(null);
  const latest = useRef(scope);
  latest.current = scope;
  const counter = useRef(0);
  const current = last?.scope === scope ? last : null;

  async function start() {
    const id = ++counter.current;
    const started = scope;
    setLast({ id, scope: started, status: "busy" });
    let outcome: Run;
    try {
      outcome = { id, scope: started, status: "done", value: await run() };
    } catch (e) {
      outcome = { id, scope: started, status: "error", message: e instanceof Error ? e.message : "Something went wrong." };
    }
    // Only this run's own slot is touched, and only if nothing it depends on changed meanwhile.
    setLast((now) => (now?.id !== id ? now : latest.current === started ? outcome : null));
  }

  const busy = current?.status === "busy";
  const button = (
    <Button busy={busy} disabled={blocked !== null} onClick={() => void start()}>
      {busy ? "Testing…" : "Test"}
    </Button>
  );
  const notice = blocked ? (
    <p className="hint">{blocked}</p>
  ) : current?.status === "error" ? (
    <Notice tone="error">{current.message}</Notice>
  ) : current?.status === "done" ? (
    <Notice tone={current.value.ok ? "ok" : "error"}>{current.value.message}</Notice>
  ) : null;
  return { button, notice, result: current?.status === "done" ? current.value : null };
}
