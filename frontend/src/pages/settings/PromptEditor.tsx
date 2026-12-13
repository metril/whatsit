import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "../../api/client.ts";
import { usePromptHistory, usePrompts, useSavePrompt } from "../../api/query.ts";
import type { PromptVersion, PromptView } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Dialog } from "../../components/Dialog.tsx";
import { Notice } from "../../components/Notice.tsx";
import { TryIt } from "./TryIt.tsx";

export const MAX = 4000;
const NOTE: Record<PromptVersion["note"], string> = { edited: "Edited", restored: "Restored", reset: "Reset", kept: "Kept" };
const CHANGED = "prompt_changed";

function When({ at }: { at: string }) {
  const d = new Date(at);
  return <time dateTime={at}>{Number.isNaN(d.getTime()) ? at : d.toLocaleString()}</time>;
}

function History({ view, onUse, busy }: { view: PromptView; onUse: (id: number) => void; busy: boolean }) {
  const history = usePromptHistory(view.name);
  const id = useId();
  return (
    <section className="stack-s" aria-labelledby={id}>
      <h4 id={id}>History</h4>
      {history.isError && <Notice tone="error">{history.error.message}</Notice>}
      {history.data?.length === 0 && <p className="muted">Nothing has been saved yet.</p>}
      <ul className="plain prompt-list">
        {history.data?.map((h) => (
          <li key={h.id} className="prompt-row">
            <span className="prompt-title">{h.saved_by ?? "Someone"}</span>
            <span className="prompt-state">
              <When at={h.saved_at} /> · {NOTE[h.note]}
            </span>
            <Button busy={busy} onClick={() => onUse(h.id)}>Use this version</Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** One prompt: the editable words, the fixed part under them, history, and a way to try a draft. */
export function PromptEditor({ view, onBack }: { view: PromptView; onBack: () => void }) {
  const prompts = usePrompts();
  const client = useQueryClient();
  const { save, reset, keep, restore } = useSavePrompt();
  const [text, setText] = useState(view.text);
  const [seen, setSeen] = useState(view.version);
  // A new version (ours, or one that arrived with a reload) replaces what is in the box.
  if (seen !== view.version) {
    setSeen(view.version);
    setText(view.text);
  }
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [changed, setChanged] = useState(false);
  const [dialog, setDialog] = useState<"reset" | "compare" | null>(null);
  const [ask, setAsk] = useState<(() => void) | null>(null);
  const conflictHead = useRef<HTMLHeadingElement>(null);
  const problemHead = useRef<HTMLHeadingElement>(null);
  const [tick, setTick] = useState(0);
  const head = useRef<HTMLHeadingElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const boxId = useId();
  const countId = useId();

  // Every state change puts focus on the heading, so a screen reader starts from the new state.
  useEffect(() => head.current?.focus(), [tick]);
  // An error or a conflict is a new state too: focus goes to its heading.
  useEffect(() => {
    if (changed) conflictHead.current?.focus();
  }, [changed]);
  useEffect(() => {
    if (problem) problemHead.current?.focus();
  }, [problem]);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [text]);

  const blank = text.trim() === "";
  const over = text.length > MAX;
  const dirty = text !== view.text;
  /** Replacing typed text asks first. */
  const guard = (job: () => void) => (dirty ? setAsk(() => job) : job());

  async function go(done: string, job: () => Promise<unknown>) {
    setBusy(true);
    setProblem(null);
    setMessage("");
    try {
      await job();
      setChanged(false);
      setMessage(done);
      setTick((t) => t + 1);
    } catch (e) {
      if (e instanceof ApiError && e.code === CHANGED) setChanged(true);
      else setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  async function reload() {
    setProblem(null);
    const fresh = (await prompts.refetch()).data?.find((v) => v.name === view.name);
    await client.invalidateQueries({ queryKey: ["prompt-history", view.name] });
    if (fresh) {
      setText(fresh.text);
      setSeen(fresh.version);
    }
    setChanged(false);
    setMessage("Reloaded.");
    setTick((t) => t + 1);
  }

  return (
    <div className="prompt-editor">
      <div className="row">
        <Button variant="quiet" onClick={onBack}>All prompts</Button>
      </div>
      <h3 tabIndex={-1} ref={head}>{view.title}</h3>
      <p className="visually-live sr-only" role="status" aria-label="Prompt messages">{message}</p>
      {message && <p className="state" aria-hidden="true">{message}</p>}

      {view.default_improved && (
        <div className="stack-s">
          <Notice>An app update improved the default for this prompt. Yours is still in use.</Notice>
          <div className="row">
            <Button onClick={() => setDialog("compare")}>Compare</Button>
            <Button busy={busy} onClick={() => guard(() => void go("Now using the new default.", () => reset(view.name, view.version)))}>Use new default</Button>
            <Button busy={busy} onClick={() => void go("Kept yours.", () => keep(view.name, view.version))}>Keep mine</Button>
          </div>
        </div>
      )}
      {changed && (
        <div className="stack-s">
          <h4 tabIndex={-1} ref={conflictHead}>Changed elsewhere</h4>
          <Notice tone="error">Someone changed this prompt. Reload it to see their version before you save.</Notice>
          <div className="row"><Button onClick={() => guard(() => void reload())}>Reload</Button></div>
        </div>
      )}
      {problem && (
        <div className="stack-s">
          <h4 tabIndex={-1} ref={problemHead}>That didn't work</h4>
          <Notice tone="error">{problem}</Notice>
        </div>
      )}

      <div className="field">
        <label htmlFor={boxId}>Prompt</label>
        <textarea
          id={boxId}
          ref={box}
          className="prompt-text"
          rows={6}
          value={text}
          spellCheck={false}
          aria-describedby={countId}
          aria-invalid={blank || over ? true : undefined}
          onChange={(e) => setText(e.target.value)}
        />
        <p id={countId} className={blank || over ? "field-error" : "hint"}>
          <span>{text.length} / {MAX}</span>
          {blank && " A blank prompt can't be saved."}
          {over && " That is too long."}
        </p>
      </div>
      <div className="stack-s">
        <p className="field-label" id={`${boxId}-fixed`}>Always sent after your text (can't be edited)</p>
        <pre className="prompt-fixed" tabIndex={0} aria-labelledby={`${boxId}-fixed`}>{view.fixed}</pre>
        <p className="hint">This part always applies, whatever you write above.</p>
      </div>
      <div className="row">
        <Button variant="primary" busy={busy} unavailable={!dirty || blank || over} onClick={() => void go("Saved.", () => save(view.name, text, view.version))}>
          {busy ? "Working…" : "Save"}
        </Button>
        {view.edited && <Button variant="danger" busy={busy} onClick={() => setDialog("reset")}>Reset to default</Button>}
      </div>

      <History view={view} busy={busy} onUse={(id) => guard(() => void go("Restored.", () => restore(view.name, id, view.version)))} />
      <TryIt view={view} text={text} blank={blank || over} announce={setMessage} />

      {dialog === "reset" && (
        <Dialog title="Reset to default?" onClose={() => setDialog(null)}>
          <p>Go back to the app's default? Your version stays in History.</p>
          {dirty && <p>Your unsaved text will be lost.</p>}
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setDialog(null)}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() => {
                setDialog(null);
                void go("Reset to the default.", () => reset(view.name, view.version));
              }}
            >
              Reset to default
            </Button>
          </div>
        </Dialog>
      )}
      {ask && (
        <Dialog title="Replace your text?" onClose={() => setAsk(null)}>
          <p>You have unsaved text. This replaces it.</p>
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setAsk(null)}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() => {
                const job = ask;
                setAsk(null);
                job();
              }}
            >
              Replace my text
            </Button>
          </div>
        </Dialog>
      )}
      {dialog === "compare" && (
        <Dialog title="Compare" onClose={() => setDialog(null)}>
          <div className="prompt-compare">
            <div>
              <p className="field-label">Yours</p>
              <pre className="prompt-fixed" tabIndex={0} aria-label="Your text">{view.text}</pre>
            </div>
            <div>
              <p className="field-label">New default</p>
              <pre className="prompt-fixed" tabIndex={0} aria-label="New default text">{view.default_text}</pre>
            </div>
          </div>
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setDialog(null)}>Close</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
