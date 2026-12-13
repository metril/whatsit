import { useState } from "react";
import { labelPreviewUrl } from "../api/client.ts";
import type { Label, LabelKind } from "../api/types.ts";
import { AdjustBox } from "./AdjustBox.tsx";
import { Button } from "./Button.tsx";

const KIND: Record<LabelKind, string> = { id_tag: "ID tag", name_qr: "Name and QR", text: "Text" };

/** One label: its picture, what kind it is, a tick to print it, and the ways to change it. All text is shown as plain text. */
export function LabelCard({
  label,
  onPick,
  onAdjust,
  onRetry,
}: {
  label: Label;
  onPick: (on: boolean) => Promise<void>;
  onAdjust: (words: string) => Promise<void>;
  onRetry: () => Promise<void>;
}) {
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const designing = label.state === "designing";
  const hasPicture = label.kind !== null && label.state !== "waiting";
  async function run(act: () => Promise<void>) {
    setBusy(true);
    setProblem(null);
    try {
      await act();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  return (
    <li className="label-card" data-state={label.state}>
      <label className="label-pick">
        <input type="checkbox" checked={label.picked} aria-label={`Print the label for ${label.name}`} aria-disabled={busy || undefined} onChange={() => !busy && void run(() => onPick(!label.picked))} />
        <span className="label-name">{label.name}</span>
      </label>
      {hasPicture && (
        <div className="label-picture" data-stale={label.stale || undefined}>
          <img src={labelPreviewUrl(label.id, label.revision)} alt={label.lines.length ? label.lines.join(", ") : label.name} />
        </div>
      )}
      {label.kind && <p className="muted label-kind">{KIND[label.kind]}</p>}
      {label.state === "waiting" && <p className="muted">Tick to make a label</p>}
      {designing && <p className="reading">Designing…</p>}
      {label.stale && !designing && <p className="muted">Made for another tape.</p>}
      {label.warnings.map((w, i) => (
        <p key={i} className="muted">{w}</p>
      ))}
      {label.state === "failed" && (
        <div className="stack-s">
          <p className="field-error">{label.problem ?? "This label could not be made."}</p>
          <div><Button unavailable={busy} onClick={() => void run(onRetry)}>Try again</Button></div>
        </div>
      )}
      {label.printed && <p className="muted">Printed by {label.printed.by}</p>}
      {problem && <p className="field-error" role="alert">{problem}</p>}
      {label.kind && label.state !== "waiting" && <AdjustBox unavailable={designing} onSend={onAdjust} />}
    </li>
  );
}
