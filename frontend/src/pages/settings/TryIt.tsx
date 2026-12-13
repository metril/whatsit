import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError } from "../../api/client.ts";
import { useCollections, useReceipts, useTryPrompt } from "../../api/query.ts";
import type { ItemHit, PromptView, TryIn, TryOut, TryRows } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Field, SelectField } from "../../components/Field.tsx";
import { ItemPicker } from "../../components/ItemPicker.tsx";
import { Notice } from "../../components/Notice.tsx";

const readPhoto = (file: File) =>
  new Promise<string>((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).replace(/^data:[^,]*,/, ""));
    r.onerror = () => reject(new Error("That photo couldn't be read."));
    r.readAsDataURL(file);
  });

function Side({ title, rows, other, draft }: { title: string; rows: TryRows; other: TryRows; draft: boolean }) {
  const there = new Map(other.rows.map((r) => [r.label, r.value]));
  const here = new Set(rows.rows.map((r) => r.label));
  // Rows only the current prompt gave are shown on the draft side as removed.
  const removed = draft ? other.rows.filter((r) => !here.has(r.label)) : [];
  return (
    <div className="try-side" role="group" aria-label={title}>
      <h5>{title}</h5>
      {rows.error && <Notice tone="error">{rows.error}</Notice>}
      <dl className="try-rows">
        {rows.rows.map((r, i) => {
          const changed = draft && there.get(r.label) !== r.value;
          return (
            <div key={i} className="try-row" data-changed={changed ? "" : undefined}>
              <dt>{r.label}</dt>
              <dd>
                {r.value}
                {changed && <span className="try-mark"> Changed</span>}
              </dd>
            </div>
          );
        })}
        {removed.map((r, i) => (
          <div key={`gone${i}`} className="try-row" data-changed="">
            <dt>{r.label}</dt>
            <dd>
              <span className="muted">Not in the draft's answer.</span>
              <span className="try-mark"> Removed</span>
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
  const collections = useCollections();
  const receipts = useReceipts();
  const [chosen, setChosen] = useState("");
  const [document, setDocument] = useState("");
  const [number, setNumber] = useState("");
  const [item, setItem] = useState<ItemHit | null>(null);
  const [picking, setPicking] = useState(false);
  const choose = useRef<HTMLButtonElement>(null);
  const list = collections.data?.collections ?? [];
  const collection = list.some((c) => c.id === chosen) ? chosen : (list[0]?.id ?? "");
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
    (kind !== "document" || (number.trim() || document) !== "") &&
    (kind !== "item" || item !== null) &&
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
      if (needsCollection) body.collection_id = collection;
      if (kind === "document") body.document_id = number.trim() || document;
      if (kind === "item" && item) body.item_id = item.id;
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
      {needsCollection && (
        <SelectField
          label="Collection"
          value={collection}
          onChange={(e) => {
            setChosen(e.target.value);
            setItem(null); // an item belongs to its collection
          }}
        >
          {list.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </SelectField>
      )}
      {kind === "document" && (
        <>
          <SelectField label="Document" value={document} onChange={(e) => setDocument(e.target.value)}>
            <option value="">Choose a document</option>
            {receipts.data?.receipts.map((r) => <option key={r.id} value={String(r.doc_id)}>{r.title}</option>)}
          </SelectField>
          <Field label="Or a document number" inputMode="numeric" value={number} onChange={(e) => setNumber(e.target.value)} autoComplete="off" hint="For a document whatsit hasn't seen yet." />
        </>
      )}
      {kind === "item" && collection && (
        <div className="stack-s">
          <p className="field-label">Item</p>
          {item && <p>{item.name}{item.place ? `, ${item.place}` : ""}</p>}
          {picking ? (
            <ItemPicker
              search={(q, signal) => api.promptItems(collection, q, signal)}
              onPick={async (hit) => {
                setItem(hit);
                setPicking(false);
              }}
              onClose={() => {
                setPicking(false);
                setTimeout(() => choose.current?.focus(), 0);
              }}
            />
          ) : (
            <div className="row">
              <Button ref={choose} onClick={() => setPicking(true)}>{item ? "Choose another item" : "Choose an item"}</Button>
            </div>
          )}
        </div>
      )}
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
            <Side title="Current prompt" rows={out.current} other={out.draft} draft={false} />
            <Side title="Draft" rows={out.draft} other={out.current} draft />
          </div>
        </div>
      )}
    </section>
  );
}
