import { useEffect, useId, useRef, useState } from "react";
import { Button } from "./Button.tsx";

export const ADJUST_MAX = 300;

/** "Adjust": the person's words go back to the AI and the label is designed again. */
export function AdjustBox({ onSend, unavailable }: { onSend: (words: string) => Promise<void>; unavailable?: boolean }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const back = useRef(false);
  useEffect(() => {
    if (open) area.current?.focus();
    else if (back.current) {
      back.current = false;
      opener.current?.focus();
    }
  }, [open]);

  if (!open) {
    return (
      <Button ref={opener} unavailable={unavailable} onClick={() => setOpen(true)}>
        Adjust
      </Button>
    );
  }
  const text = words.trim();
  async function send() {
    if (!text) return;
    setBusy(true);
    setProblem(null);
    try {
      await onSend(text);
      back.current = true;
      setWords("");
      setOpen(false);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  return (
    <div className="correct-box">
      <div className="field">
        <label htmlFor={id}>Tell AI how to change it</label>
        <textarea ref={area} id={id} aria-describedby={`${id}-n`} rows={3} maxLength={ADJUST_MAX} value={words} onChange={(e) => setWords(e.target.value)} />
        <p id={`${id}-n`} className="muted">{words.length} of {ADJUST_MAX}</p>
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
      <div className="row">
        <Button variant="primary" busy={busy} unavailable={!text} onClick={() => void send()}>
          Send
        </Button>
        <Button
          onClick={() => {
            back.current = true;
            setOpen(false);
          }}
        >
          Cancel
        </Button>
      </div>
    </div>
  );
}
