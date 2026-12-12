import { useId } from "react";
import type { ComponentProps, ReactNode } from "react";

interface Shared {
  label: string;
  hint?: ReactNode;
  error?: string | null;
}

export function Field({ label, hint, error, id, ...input }: Shared & ComponentProps<"input">) {
  const auto = useId();
  const inputId = id ?? auto;
  const describedBy = [hint && `${inputId}-hint`, error && `${inputId}-err`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label htmlFor={inputId}>{label}</label>
      <input id={inputId} {...input} aria-describedby={describedBy} aria-invalid={error ? true : undefined} />
      {hint && <p className="hint" id={`${inputId}-hint`}>{hint}</p>}
      {error && <p className="field-error" id={`${inputId}-err`} role="alert">{error}</p>}
    </div>
  );
}

export function SelectField({ label, hint, id, children, ...select }: Shared & ComponentProps<"select">) {
  const auto = useId();
  const selectId = id ?? auto;
  return (
    <div className="field">
      <label htmlFor={selectId}>{label}</label>
      <select id={selectId} {...select} aria-describedby={hint ? `${selectId}-hint` : undefined}>{children}</select>
      {hint && <p className="hint" id={`${selectId}-hint`}>{hint}</p>}
    </div>
  );
}
