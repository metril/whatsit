import { useId } from "react";
import type { SecretDraft } from "../lib/diff.ts";
import { Button } from "./Button.tsx";
import { Field } from "./Field.tsx";

interface Props {
  label: string;
  saved: boolean;
  draft: SecretDraft;
  onChange: (next: SecretDraft) => void;
  hint?: string;
}

/** A saved secret is never shown: only that it exists, with Replace and Remove. */
export function SecretField({ label, saved, draft, onChange, hint }: Props) {
  const id = useId();
  if (saved && draft === undefined) {
    return (
      <div className="secret" role="group" aria-labelledby={id}>
        <span className="field-label" id={id}>{label}</span>
        <div className="secret-state">
          <strong>Saved</strong>
          <Button variant="quiet" onClick={() => onChange("")}>Replace</Button>
          <Button variant="quiet" onClick={() => onChange(null)}>Remove</Button>
        </div>
      </div>
    );
  }
  if (draft === null) {
    return (
      <div className="secret" role="group" aria-labelledby={id}>
        <span className="field-label" id={id}>{label}</span>
        <div className="secret-state">
          <span>Will be removed when you save.</span>
          <Button variant="quiet" onClick={() => onChange(undefined)}>Undo</Button>
        </div>
      </div>
    );
  }
  return (
    <div className="stack-s">
      <Field
        label={label}
        hint={hint}
        type="password"
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        value={draft ?? ""}
        onChange={(e) => onChange(e.target.value)}
      />
      {saved && <div><Button variant="quiet" onClick={() => onChange(undefined)}>Keep the saved one</Button></div>}
    </div>
  );
}
