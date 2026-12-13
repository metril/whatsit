import type { ReactNode } from "react";

/** One suggested change: what is there now, what is suggested and why, with a tick to take it. All text is plain. */
export function FieldDiff({
  id,
  label,
  now,
  suggested,
  reason,
  note,
  checked,
  onChange,
  changed,
  disabled,
}: {
  id: string;
  label: string;
  now: ReactNode;
  suggested: ReactNode;
  reason: string;
  /** A plain line about what ticking does. */
  note?: string;
  checked: boolean;
  onChange: (on: boolean) => void;
  /** Someone changed this in Homebox after it was looked at: it can't be ticked. */
  changed?: boolean;
  disabled?: boolean;
}) {
  const reasonId = `${id}-why`;
  return (
    <div className="fd" data-changed={changed || undefined}>
      <div className="fd-head">
        <input id={id} type="checkbox" checked={checked && !changed} disabled={disabled || changed} aria-describedby={reasonId} onChange={(e) => onChange(e.target.checked)} />
        <label htmlFor={id}>{label}</label>
        {changed && <span className="fd-changed">Changed in Homebox</span>}
      </div>
      <dl className="fd-rows">
        <div>
          <dt>Now</dt>
          <dd>{now === null || now === "" ? <span className="muted">Nothing</span> : now}</dd>
        </div>
        <div>
          <dt>Suggested</dt>
          <dd>{suggested}</dd>
        </div>
      </dl>
      <p className="fd-reason muted" id={reasonId}>
        {reason}
        {note && <> {note}</>}
      </p>
    </div>
  );
}
