import { useState } from "react";
import type { Draft, SureOut } from "../api/types.ts";
import { Button } from "./Button.tsx";

const looks = (n: number) => (n === 1 ? "1 needs a look" : `${n} need a look`);

/**
 * Above the save bar: one tap approves every draft the server calls sure. The counts are of what the
 * sheet shows; the server decides again when it is pressed, and says how many it approved.
 */
export function SureBar({ drafts, onApprove }: { drafts: Draft[]; onApprove: () => Promise<SureOut> }) {
  const ready = drafts.filter((d) => d.state === "ready");
  const sure = ready.filter((d) => d.sure).length;
  const rest = ready.length - sure;
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  if (sure === 0 && !said && !problem) return null;

  async function press() {
    setBusy(true);
    setSaid(null);
    setProblem(null);
    try {
      const r = await onApprove();
      setSaid(`${r.approved} approved.${r.left > 0 ? ` ${looks(r.left)}.` : ""}`);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  return (
    <div className="sure-bar">
      <div className="save-line">
        {sure > 0 && (
          <>
            <Button variant="primary" busy={busy} onClick={() => void press()}>Approve {sure} sure</Button>
            {rest > 0 && <p>{looks(rest)}</p>}
          </>
        )}
        <p role="status" aria-live="polite" className="sure-said">{said}</p>
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </div>
  );
}
