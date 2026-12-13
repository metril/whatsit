import { useId, useRef, useState } from "react";
import { api } from "../api/client.ts";
import type { DocField, DocLine, DocProposal } from "../api/types.ts";
import { FIELD_NAMES } from "../lib/docFields.ts";
import { dollars } from "../lib/money.ts";
import { Button } from "./Button.tsx";
import { ItemPicker } from "./ItemPicker.tsx";


const shown = (p: DocProposal) => (p.field === "purchase_price" && Number.isFinite(Number(p.value)) ? dollars(Number(p.value)) : p.value);

/** One line of a receipt: what it says, the item it was matched to, and what would be filled in. */
export function ReceiptLine({
  receiptId,
  line,
  editable,
  onChange,
  onRetry,
}: {
  receiptId: string;
  line: DocLine;
  /** Only while the receipt is waiting for approval. */
  editable: boolean;
  /** Rejects with what to say if the change was refused. */
  onChange: (itemId: string | null, replace: DocField[]) => Promise<void>;
  onRetry?: () => void;
}) {
  const [picking, setPicking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const id = useId();
  const opener = useRef<HTMLDivElement>(null);
  const close = () => {
    setPicking(false);
    // The picker is gone: put focus back where it came from.
    requestAnimationFrame(() => opener.current?.querySelector("button")?.focus());
  };
  const replacing = line.proposals.filter((p) => p.replace).map((p) => p.field);

  async function change(itemId: string | null, replace: DocField[]) {
    setBusy(true);
    setProblem(null);
    try {
      await onChange(itemId, replace);
      if (picking) close();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  const price = line.unit_price === null ? null : `${line.quantity && line.quantity > 1 ? `${line.quantity} × ` : ""}${dollars(line.unit_price)}`;

  return (
    <li className="rline" data-state={line.state}>
      <div className="rline-head">
        <p className="rline-text">{line.text}</p>
        {price && <p className="rline-price">{price}</p>}
      </div>
      <div className="rline-item" ref={opener}>
        {line.item ? <p className="rline-name">{line.item.name}</p> : <p className="muted">No item</p>}
        {editable && !picking && (
          <Button busy={busy} onClick={() => setPicking(true)}>{line.item ? "Change item" : "Choose an item"}</Button>
        )}
        {editable && line.item && !picking && <Button variant="quiet" busy={busy} onClick={() => void change(null, [])}>Remove item</Button>}
      </div>
      {picking && (
        <ItemPicker
          search={(q, signal) => api.receiptItems(receiptId, q, signal)}
          onPick={(item) => change(item.id, [])}
          onClose={close}
        />
      )}
      {line.reason && <p className="muted rline-reason">{line.reason}</p>}
      {line.shared && <p className="rline-shared">This item is also on an earlier line. It is filled once.</p>}
      {line.item && line.proposals.length > 0 && (
        <ul className="rline-fill" aria-label="What would be filled in">
          {line.proposals.map((p, i) => (
            <li key={p.field}>
              <span>{FIELD_NAMES[p.field]}: {shown(p)}</span>
              {p.current !== null && (
                <span className="rline-now">
                  <span className="muted">Now: {p.current} · </span>
                  {editable ? (
                    <span className="check">
                      <input
                        id={`${id}-${i}`}
                        type="checkbox"
                        checked={p.replace}
                        disabled={busy}
                        aria-label={`Replace ${FIELD_NAMES[p.field].toLowerCase()}`}
                        onChange={(e) => void change(line.item!.id, e.target.checked ? [...replacing, p.field] : replacing.filter((f) => f !== p.field))}
                      />
                      <label htmlFor={`${id}-${i}`}>Replace</label>
                    </span>
                  ) : (
                    <span>{p.replace ? "Replaced" : "Kept"}</span>
                  )}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {line.state === "saved" && <p className="rline-ok"><span aria-hidden="true">✓ </span>Saved</p>}
      {line.state === "failed" && (
        <div className="rline-failed">
          <p className="field-error" role="alert">{line.problem ?? "This line didn't save."}</p>
          {onRetry && <Button onClick={onRetry}>Try again</Button>}
        </div>
      )}
      {problem && <p className="field-error" role="alert">{problem}</p>}
    </li>
  );
}
