import { useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import type { Draft } from "../api/types.ts";
import { Button } from "./Button.tsx";

export const CORRECT_MAX = 500;

/**
 * Words not sent yet, by draft. The sheet moves the editor when the window crosses its wide size (a
 * tablet is turned), which makes a new box: an open one comes back open, with its words.
 */
const unsent = new WeakMap<QueryClient, Map<string, string>>();
function unsentOf(client: QueryClient) {
  const known = unsent.get(client) ?? new Map<string, string>();
  unsent.set(client, known);
  return known;
}

/**
 * "Tell AI what's wrong": the person's words go back with the photos and the answer replaces this item.
 * Until the poll shows the result the item says it is being corrected.
 */
export function CorrectBox({ draft, onSend }: { draft: Draft; onSend: (words: string) => Promise<void> }) {
  const id = useId();
  const kept = unsentOf(useQueryClient());
  const [open, setOpen] = useState(() => kept.has(draft.id));
  const [words, setWords] = useState(() => kept.get(draft.id) ?? "");
  const pressed = useRef(false); // a box that only came back takes no focus
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const status = useRef<HTMLParagraphElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const back = useRef<"opener" | "status" | null>(null);
  useEffect(() => {
    if (open && pressed.current) area.current?.focus();
  }, [open]);
  const was = useRef(draft.correcting);
  useEffect(() => {
    // The "Correcting…" line goes when the result arrives: focus that was on it moves to the button.
    if (was.current && !draft.correcting && (document.activeElement === document.body || document.activeElement === null)) opener.current?.focus();
    was.current = draft.correcting;
  }, [draft.correcting]);
  useEffect(() => {
    // After closing, focus goes to what is there now: the button, or the "Correcting…" line.
    if (open || !back.current) return;
    (back.current === "status" ? status.current : opener.current)?.focus();
    back.current = null;
  }, [open, draft.correcting]);

  if (draft.correcting) {
    return (
      <p ref={status} className="reading" role="status" tabIndex={-1}>
        Correcting…
      </p>
    );
  }
  if (!open) {
    return (
      <Button
        ref={opener}
        onClick={() => {
          pressed.current = true;
          kept.set(draft.id, words);
          setOpen(true);
        }}
      >
        Tell AI what's wrong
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
      back.current = "status";
      kept.delete(draft.id);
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
        <label htmlFor={id}>What's wrong?</label>
        <textarea ref={area} id={id} aria-describedby={`${id}-n`} rows={3} maxLength={CORRECT_MAX} value={words} onChange={(e) => {
            kept.set(draft.id, e.target.value);
            setWords(e.target.value);
          }} />
        <p id={`${id}-n`} className="muted">{words.length} of {CORRECT_MAX}</p>
      </div>
      {problem && <p className="field-error" role="alert">{problem}</p>}
      <div className="row">
        <Button variant="primary" busy={busy} unavailable={!text} onClick={() => void send()}>
          Send correction
        </Button>
        <Button
          onClick={() => {
            back.current = "opener";
            kept.delete(draft.id);
            setOpen(false);
          }}
        >
          Cancel
        </Button>
      </div>
    </div>
  );
}
