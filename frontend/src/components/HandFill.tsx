import { useState } from "react";
import type { FormEvent } from "react";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { Field } from "./Field.tsx";
import { Notice } from "./Notice.tsx";

/** "Fill in by hand": a name and how many. The other details come with the editor. */
export function HandFill({ n, onSave, onClose }: { n: number; onSave: (name: string, quantity: number) => Promise<void>; onClose: () => void }) {
  const [name, setName] = useState("");
  const [many, setMany] = useState("1");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const qty = Number(many);
  const nameError = name.trim() === "" ? "Give it a name." : null;
  const manyError = Number.isInteger(qty) && qty >= 1 && qty <= 9999 ? null : "Enter a whole number from 1 to 9999.";
  const [tried, setTried] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setTried(true);
    if (nameError || manyError) return;
    setBusy(true);
    setProblem(null);
    try {
      await onSave(name.trim(), qty);
      onClose();
    } catch (err) {
      setProblem(err instanceof Error ? err.message : "That didn't work. Try again.");
      setBusy(false);
    }
  }
  return (
    <Dialog title={`Fill in item ${n} by hand`} onClose={onClose}>
      <form className="stack-s" onSubmit={(e) => void submit(e)} noValidate>
        <Field label="Name" value={name} maxLength={200} autoComplete="off" data-autofocus="" onChange={(e) => setName(e.target.value)} error={tried ? nameError : null} />
        <Field label="How many" inputMode="numeric" autoComplete="off" value={many} onChange={(e) => setMany(e.target.value)} error={tried ? manyError : null} />
        {problem && <Notice tone="error">{problem}</Notice>}
        <div className="row">
          <Button type="submit" variant="primary" busy={busy}>Save</Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </Dialog>
  );
}
