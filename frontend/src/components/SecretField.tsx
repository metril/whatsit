import { useEffect, useId, useRef } from "react";
import type { SecretDraft } from "../lib/diff.ts";
import { Button } from "./Button.tsx";
import { Field } from "./Field.tsx";

interface Props {
  label: string;
  saved: boolean;
  draft: SecretDraft;
  onChange: (next: SecretDraft) => void;
  hint?: string;
  /** Some secrets can only be replaced, not cleared. */
  removable?: boolean;
}

type Target = "input" | "undo" | "replace";

/** A saved secret is never shown: only that it exists, with Replace and Remove. */
export function SecretField({ label, saved, draft, onChange, hint, removable = true }: Props) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const undo = useRef<HTMLButtonElement>(null);
  const replace = useRef<HTMLButtonElement>(null);
  const next = useRef<Target | null>(null);

  // The control that was clicked disappears, so focus goes to the one that replaces it.
  useEffect(() => {
    const target = next.current && { input: input.current, undo: undo.current, replace: replace.current }[next.current];
    next.current = null;
    target?.focus();
  });
  const go = (to: Target, value: SecretDraft) => {
    next.current = to;
    onChange(value);
  };

  if (saved && draft === undefined) {
    return (
      <div className="secret" role="group" aria-labelledby={id}>
        <span className="field-label" id={id}>{label}</span>
        <div className="secret-state">
          <strong>Saved</strong>
          <Button variant="quiet" ref={replace} onClick={() => go("input", "")}>Replace</Button>
          {removable && <Button variant="quiet" onClick={() => go("undo", null)}>Remove</Button>}
        </div>
        {hint && <p className="hint">{hint}</p>}
      </div>
    );
  }
  if (draft === null) {
    return (
      <div className="secret" role="group" aria-labelledby={id}>
        <span className="field-label" id={id}>{label}</span>
        <div className="secret-state">
          <span>Will be removed when you save.</span>
          <Button variant="quiet" ref={undo} onClick={() => go("replace", undefined)}>Undo</Button>
        </div>
      </div>
    );
  }
  return (
    <div className="stack-s">
      <Field
        label={label}
        hint={hint}
        ref={input}
        type="password"
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        value={draft ?? ""}
        onChange={(e) => onChange(e.target.value)}
      />
      {saved && <div><Button variant="quiet" ref={replace} onClick={() => go("replace", undefined)}>Keep the saved one</Button></div>}
    </div>
  );
}
