import { useEffect, useId, useRef, useState } from "react";
import { ApiError } from "../../api/client.ts";
import { useTryPrompt } from "../../api/query.ts";
import type { PromptView, TryIn, TryOut, TryRows } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Field } from "../../components/Field.tsx";
import { Notice } from "../../components/Notice.tsx";

const readPhoto = (file: File) =>
  new Promise<string>((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).replace(/^data:[^,]*,/, ""));
    r.onerror = () => reject(new Error("That photo couldn't be read."));
    r.readAsDataURL(file);
  });

function Side({ title, rows, other, mark }: { title: string; rows: TryRows; other: TryRows; mark: boolean }) {
  const shown = new Map(other.rows.map((r) => [r.label, r.value]));
  return (
    <div className="try-side" role="group" aria-label={title}>
      <h5>{title}</h5>
      {rows.error && <Notice tone="error">{rows.error}</Notice>}
      <dl className="try-rows">
        {rows.rows.map((r) => (
          <div key={r.label} className="try-row" data-changed={mark && shown.get(r.label) !== r.value ? "" : undefined}>
            <dt>{r.label}</dt>
            <dd>
              {r.value}
              {mark && shown.get(r.label) !== r.value && <span className="try-mark"> Changed</span>}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/** Runs the draft and the saved words on one example. Nothing is kept. */
export function TryIt({ view, text, blank, announce }: { view: PromptView; text: string; blank: boolean; announce: (m: string) => void }) {
  const tryPrompt = useTryPrompt();
  const kind = view.try_input;
  const [file, setFile] = useState<File | null>(null);
  const [words, setWords] = useState("");
  const [collection, setCollection] = useState("");
  const [document, setDocument] = useState("");
  const [item, setItem] = useState("");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [out, setOut] = useState<TryOut | null>(null);
  const [paused, setPaused] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const head = useRef<HTMLHeadingElement>(null);
  const stop = useRef<AbortController | null>(null);
  const id = useId();
  useEffect(() => () => stop.current?.abort(), []);

  const photo = kind === "photo" || kind === "photo_words" || kind === "photo_collection";
  const needsCollection = kind === "photo_collection" || kind === "document" || kind === "item" || kind === "question";
  const ready =
    !blank &&
    (!photo || file !== null) &&
    (kind !== "photo_words" || words.trim() !== "") &&
    (!needsCollection || collection.trim() !== "") &&
    (kind !== "document" || document.trim() !== "") &&
    (kind !== "item" || item.trim() !== "") &&
    (kind !== "question" || question.trim() !== "");

  async function run() {
    setBusy(true);
    setOut(null);
    setPaused(null);
    setProblem(null);
    announce("");
    const ctl = new AbortController();
    stop.current = ctl;
    try {
      const body: TryIn = { text };
      if (photo && file) body.photo = await readPhoto(file);
      if (kind === "photo_words") body.words = words.trim();
      if (needsCollection) body.collection_id = collection.trim();
      if (kind === "document") body.document_id = document.trim();
      if (kind === "item") body.item_id = item.trim();
      if (kind === "question") body.question = question.trim();
      setOut(await tryPrompt(view.name, body, ctl.signal));
      announce("Try finished.");
    } catch (e) {
      if (ctl.signal.aborted) return;
      if (e instanceof ApiError && e.code === "ai_paused") setPaused(e.message);
      else setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
    setTimeout(() => head.current?.focus(), 0);
  }

  return (
    <section className="stack-s" aria-labelledby={`${id}-h`}>
      <h4 id={`${id}-h`}>Try it</h4>
      <p className="hint">Runs the AI twice. Counts toward the monthly limit.</p>
      <p className="hint">Nothing is saved to Homebox, and your text isn't saved either.</p>
      {photo && (
        <div className="field">
          <label htmlFor={`${id}-photo`}>Photo</label>
          <input id={`${id}-photo`} type="file" accept="image/*" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </div>
      )}
      {kind === "photo_words" && <Field label="What to correct" value={words} onChange={(e) => setWords(e.target.value)} autoComplete="off" />}
      {needsCollection && <Field label="Collection id" value={collection} onChange={(e) => setCollection(e.target.value)} autoComplete="off" hint="From the collection's address in Homebox." />}
      {kind === "document" && <Field label="Document id" inputMode="numeric" value={document} onChange={(e) => setDocument(e.target.value)} autoComplete="off" hint="The document's number in Paperless." />}
      {kind === "item" && <Field label="Item id" value={item} onChange={(e) => setItem(e.target.value)} autoComplete="off" hint="From the item's address in Homebox." />}
      {kind === "question" && <Field label="Question" value={question} onChange={(e) => setQuestion(e.target.value)} autoComplete="off" />}
      <div className="row">
        <Button busy={busy} unavailable={!ready} onClick={() => void run()}>{busy ? "Trying…" : "Try it"}</Button>
      </div>
      {paused !== null && (
        <div className="stack-s">
          <h5 tabIndex={-1} ref={head}>Paused</h5>
          <Notice>AI is paused. Trying needs it on.</Notice>
          <p>{paused}</p>
        </div>
      )}
      {problem && (
        <div className="stack-s">
          <h5 tabIndex={-1} ref={head}>Try failed</h5>
          <Notice tone="error">{problem}</Notice>
        </div>
      )}
      {out && (
        <div className="stack-s">
          <h5 tabIndex={-1} ref={head}>Results</h5>
          <div className="try-sides">
            <Side title="Current prompt" rows={out.current} other={out.draft} mark={false} />
            <Side title="Draft" rows={out.draft} other={out.current} mark />
          </div>
        </div>
      )}
    </section>
  );
}
