import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api, ApiError } from "../api/client.ts";
import { putDraft, useCustomFields, useSessionTags } from "../api/query.ts";
import type { Box, Draft, DraftEdit, ItemHit, Photo } from "../api/types.ts";
import { useDrafts as useTouched } from "../lib/drafts.ts";
import { Button } from "./Button.tsx";
import { CorrectBox } from "./CorrectBox.tsx";
import { CropBox } from "./CropBox.tsx";
import { DuplicateNotice } from "./DuplicateNotice.tsx";
import { ItemPicker } from "./ItemPicker.tsx";
import { Field } from "./Field.tsx";
import { Marks } from "./FrameResult.tsx";
import { Notice } from "./Notice.tsx";
import { SizeButtons } from "./SizeButtons.tsx";
import { TagPicker } from "./TagPicker.tsx";
import { useUndo } from "./useUndo.tsx";

type Text = "name" | "description" | "manufacturer" | "model_number" | "serial_number" | "size" | "notes";
/** Only what the person touched: `quantity` stays text until it is checked. */
interface Touched extends Partial<Record<Text, string>> {
  quantity?: string;
  tags?: string[];
  new_tags?: string[];
  crop?: Box | null;
  photo_id?: string;
  custom?: Record<string, string>;
}
const TEXT: Text[] = ["name", "description", "manufacturer", "model_number", "serial_number", "size", "notes"];
const CROP_WAIT_MS = 350; // arrow keys come quickly: one change is sent when they stop
const QTY_MAX = 100_000;
const badQuantity = (text: string) => !/^\d+$/.test(text.trim()) || Number(text) < 1 || Number(text) > QTY_MAX;
const QTY_TEXT = `Enter a whole number from 1 to ${QTY_MAX}.`;
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function Area({ label, ...p }: { label: string } & React.ComponentProps<"textarea">) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <textarea id={id} rows={3} {...p} />
    </div>
  );
}

/** Which refusals belong beside the size and which beside the buttons. */
const SIZE_CODES = new Set(["needs_size", "check_size"]);

/**
 * One item found in a photo, to check and change. The crop and the size are side by side, before
 * Approve. Fields save when they lose focus; only what was touched is sent, with the revision seen.
 */
type Opener = "add" | "notice" | "choose";

export function DraftEditor({
  draft,
  photos,
  sessionId,
  collectionId,
  recent,
  stale,
  followId,
  onLost,
  guard,
}: {
  draft: Draft;
  photos: Photo[];
  sessionId: string;
  collectionId?: string;
  recent: string[];
  stale?: boolean;
  followId?: string;
  /** Called when what was waiting could not be sent as the editor closed: the editor is gone, so the page says it. */
  onLost?: (message: string) => void;
  /** Lets the page ask, before it closes, whether a quantity still needs fixing (and shows it); null takes the check away. */
  guard?: (id: string, check: (() => boolean) | null) => void;
}) {
  const client = useQueryClient();
  const tags = useSessionTags(sessionId, true);
  const fields = useCustomFields();
  const { draft: touched, set, settle } = useTouched<Touched>();
  const latest = useRef({ touched, draft });
  const revision = useRef(draft.revision);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ size: boolean; text: string } | null>(null);
  const [qtyError, setQtyError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [picker, setPicker] = useState<{ suggested?: ItemHit; from: Opener } | null>(null);
  const root = useRef<HTMLElement>(null);
  const refocus = useRef<Opener | null>(null);
  /** Close the picker and put focus on a control that is still there, as the one that opened it is gone. */
  const closePicker = (to: Opener) => {
    refocus.current = to;
    setPicker(null);
  };
  useEffect(() => {
    if (picker || !refocus.current) return;
    const there = root.current?.querySelector<HTMLElement>(`[data-opener="${refocus.current}"]`);
    if (!there) return; // the answer that brings it up may still be on its way
    there.focus();
    refocus.current = null;
  }, [picker, draft.target_id, draft.duplicates]);
  const sizeInput = useRef<HTMLInputElement>(null);
  const sendRef = useRef<() => Promise<boolean>>(async () => true);
  const lostRef = useRef(onLost);
  lostRef.current = onLost;
  useEffect(() => {
    latest.current = { touched, draft };
    revision.current = Math.max(revision.current, draft.revision);
  });
  // Leaving (Close, Escape, another item) sends what is still waiting: nothing typed or cropped is lost.
  useEffect(
    () => () => {
      clearTimeout(timer.current);
      const mine = latest.current.touched;
      if (Object.keys(mine).length === 0) return;
      const name = latest.current.draft.name || "this item";
      void sendRef.current().then((ok) => {
        if (!ok) lostRef.current?.(`Your change to ${name} wasn't saved.`);
      });
    },
    [],
  );
  useEffect(() => {
    if (!guard) return;
    const id = draft.id;
    guard(id, () => {
      const q = latest.current.touched.quantity;
      if (q === undefined || q === String(latest.current.draft.quantity) || !badQuantity(q)) return false;
      setQtyError(QTY_TEXT);
      return true;
    });
    return () => guard(id, null);
  }, [guard, draft.id]);

  const undoing = useUndo(() => void client.invalidateQueries({ queryKey: ["drafts", sessionId] }));
  const locked = draft.state === "saving" || draft.state === "saved" || draft.state === "skipped" || draft.correcting;
  const value = (k: Text) => touched[k] ?? draft[k];
  const crop = "crop" in touched ? (touched.crop ?? null) : draft.crop;

  const refresh = () => void client.invalidateQueries({ queryKey: ["drafts", sessionId] });
  /** One call at a time, each with the newest revision known when it starts. */
  const run = <T,>(job: () => Promise<T>) => {
    const next = queue.current.then(job, job);
    queue.current = next.catch(() => {});
    return next;
  };
  const took = (made: Draft) => {
    revision.current = Math.max(revision.current, made.revision);
    latest.current = { ...latest.current, draft: made }; // the next call in the queue starts from this
    putDraft(client, sessionId, made);
  };

  /** Sends what was touched (and `extra`), if it differs from what is saved. Returns whether the editor may go on. */
  function send(extra: Touched = {}): Promise<boolean> {
    clearTimeout(timer.current);
    return run(async () => {
      const { touched: mine, draft: now } = latest.current;
      const all: Touched = { ...mine, ...extra };
      const body: Omit<DraftEdit, "revision"> = {};
      for (const k of TEXT) if (all[k] !== undefined && all[k] !== now[k]) body[k] = all[k];
      if (all.quantity !== undefined && all.quantity !== String(now.quantity)) {
        if (badQuantity(all.quantity)) {
          setQtyError(QTY_TEXT);
          return false;
        }
        body.quantity = Number(all.quantity);
      }
      setQtyError(null);
      if (all.tags && !same(all.tags, now.tags.map((t) => t.id))) body.tags = all.tags;
      if (all.new_tags && !same(all.new_tags, now.new_tags)) body.new_tags = all.new_tags;
      if ("crop" in all && !same(all.crop, now.crop)) body.crop = all.crop ?? null;
      if (all.photo_id && all.photo_id !== now.photo_id) body.photo_id = all.photo_id;
      if (all.custom) {
        const merged = Object.fromEntries(Object.entries({ ...now.custom, ...all.custom }).filter(([, v]) => v.trim() !== ""));
        if (!same(merged, now.custom ?? {})) body.custom = merged;
      }
      if (Object.keys(body).length === 0) {
        settle(all);
        return true;
      }
      try {
        const made = await api.editDraft(now.id, { revision: revision.current, ...body });
        took(made);
        settle(all);
        // A field the admin has since removed is left out by the server: say so.
        setNote(made.dropped_custom?.length ? "A custom field that was removed in Settings was left out." : null);
        setProblem(null);
        return true;
      } catch (e) {
        if (e instanceof ApiError && e.code === "draft_changed") {
          setNote("Someone else changed this. Showing their version.");
          settle(all); // what was typed is dropped: theirs is shown
          setQtyError(null);
          refresh();
        } else setProblem({ size: false, text: e instanceof Error ? e.message : "That didn't work. Try again." });
        return false;
      }
    });
  }
  useEffect(() => {
    sendRef.current = send;
  });
  const after = () => void send();

  const [approvedHere, setApprovedHere] = useState(false); // said out loud only when this editor approved it
  async function act(kind: "approve" | "skip" | "reopen") {
    setBusy(true);
    if (kind === "approve") setApprovedHere(true);
    setProblem(null);
    const ok = kind === "reopen" || (await send());
    if (ok) {
      await run(async () => {
        try {
          took(await api[kind](latest.current.draft.id, revision.current));
          setNote(null);
        } catch (e) {
          if (e instanceof ApiError && e.code === "draft_changed") {
            setNote("Someone else changed this. Showing their version.");
            refresh();
          } else if (e instanceof ApiError) {
            const size = SIZE_CODES.has(e.code);
            setProblem({ size, text: e.message });
            if (size) {
              sizeInput.current?.focus(); // on a phone the size is far above Approve
              sizeInput.current?.scrollIntoView?.({ block: "center" });
            }
          }
          else setProblem({ size: false, text: "That didn't work. Try again." });
        }
      });
    }
    setBusy(false);
  }
  /** "It has no size" and "Confirm": typed text goes first, then the server settles the check. */
  async function sizeAction(size_action: "confirm" | "no_size") {
    if (!(await send())) return;
    await run(async () => {
      try {
        took(await api.editDraft(latest.current.draft.id, { revision: revision.current, size_action }));
        setProblem(null);
      } catch (e) {
        setProblem({ size: false, text: e instanceof Error ? e.message : "That didn't work. Try again." });
      }
    });
  }
  /** "It's different": typed text goes first, then the server drops the warning. */
  async function different() {
    setBusy(true);
    if (await send()) {
      await run(async () => {
        try {
          took(await api.editDraft(latest.current.draft.id, { revision: revision.current, dup_action: "different" }));
          setProblem(null);
        } catch (e) {
          setProblem({ size: false, text: e instanceof Error ? e.message : "That didn't work. Try again." });
        }
      });
    }
    setBusy(false);
  }
  /** Aim at an item in Homebox, or (null) back at a new one. A refusal is thrown with the server's words. */
  async function aim(item: ItemHit | null, addQuantity: boolean) {
    if (!(await send())) throw new Error("Fix what is marked above first.");
    await run(async () => {
      try {
        took(await api.setTarget(latest.current.draft.id, { revision: revision.current, item_id: item?.id ?? null, add_quantity: addQuantity }));
        setNote(null);
        setProblem(null);
        closePicker("choose");
      } catch (e) {
        if (e instanceof ApiError && e.code === "draft_changed") refresh();
        throw e;
      }
    });
  }
  async function aimNew() {
    setBusy(true);
    try {
      await aim(null, false);
    } catch (e) {
      setProblem({ size: false, text: e instanceof Error ? e.message : "That didn't work. Try again." });
    }
    setBusy(false);
  }
  /** Send what was typed first, then the person's words; the item says "Correcting…" until a poll shows the result. */
  async function correct(words: string) {
    if (!(await send())) throw new Error("Fix what is marked above first.");
    await run(async () => {
      try {
        took(await api.correct(latest.current.draft.id, revision.current, words));
        setNote(null);
        setProblem(null);
      } catch (e) {
        if (e instanceof ApiError && e.code === "draft_changed") refresh();
        throw e;
      }
    });
  }
  /** A copy beside this item: one, without the serial number and size. It appears with the next read. */
  async function splitOff() {
    setBusy(true);
    if (await send()) {
      await run(async () => {
        try {
          await api.split(latest.current.draft.id, revision.current);
          setNote(null);
          setProblem(null);
        } catch (e) {
          if (e instanceof ApiError && e.code === "draft_changed") {
            setNote("Someone else changed this. Showing their version.");
          } else setProblem({ size: false, text: e instanceof Error ? e.message : "That didn't work. Try again." });
        }
        refresh();
      });
    }
    setBusy(false);
  }
  const cropChanged = (c: Box | null) => {
    set("crop", c);
    clearTimeout(timer.current);
    timer.current = setTimeout(after, CROP_WAIT_MS);
  };

  const sizeError = problem?.size ? problem.text : null;
  const otherProblem = problem && !problem.size ? problem.text : null;
  const text = (k: Text, label: string, extra: Partial<React.ComponentProps<typeof Field>> = {}) => (
    <Field label={label} value={value(k)} readOnly={locked} autoComplete="off" onChange={(e) => set(k, e.target.value)} onBlur={after} {...extra} />
  );
  const area = (k: Text, label: string, max: number): ReactNode => (
    <Area label={label} value={value(k)} readOnly={locked} maxLength={max} onChange={(e) => set(k, e.target.value)} onBlur={after} />
  );
  const state = draft.state;
  const configured = fields.data?.map((c) => c.name) ?? [];
  const customNames = [...configured, ...Object.keys(draft.custom ?? {}).filter((k) => !configured.includes(k))];
  const customHint = draft.target_id ? "Not saved when you add to an item that already exists." : "Added only if the item has no field of this name.";
  return (
    <article ref={root} className="draft-editor" data-state={state} data-stale={stale || undefined} aria-label={`Details: ${draft.name || "unnamed item"}`}>
      <div className="de-photo" role="group" aria-label="Photo and size">
        <CropBox photos={photos} photoId={draft.photo_id} crop={crop} readOnly={locked} onChange={cropChanged} followId={followId} onUsePhoto={(id) => void send({ photo_id: id })} />
        <div className="de-size">
          <Marks drafts={[draft]} />
          {text("size", "Size", { ref: sizeInput, error: sizeError, onChange: (e) => set("size", e.target.value) })}
          {!locked && (
            <SizeButtons
              checks={draft.checks}
              size={draft.size}
              recent={recent}
              onNoSize={() => void sizeAction("no_size")}
              onConfirm={() => void sizeAction("confirm")}
              onPick={(s) => void send({ size: s })}
            />
          )}
        </div>
      </div>

      <div className="de-fields">
        {text("name", "Name", { maxLength: 255 })}
        <Field
          label="How many"
          inputMode="numeric"
          autoComplete="off"
          value={touched.quantity ?? String(draft.quantity)}
          readOnly={locked}
          error={qtyError}
          onChange={(e) => set("quantity", e.target.value)}
          onBlur={after}
        />
        {text("manufacturer", "Maker", { maxLength: 255 })}
        {text("model_number", "Model", { maxLength: 255 })}
        {text("serial_number", "Serial number", { maxLength: 255 })}
        {area("description", "Description", 1000)}
        {area("notes", "Notes", 1000)}
        {customNames.length > 0 && (
          <div className="stack-s" role="group" aria-label="Custom fields">
            {customNames.map((n) => (
              <Field
                key={n}
                label={n}
                value={touched.custom?.[n] ?? draft.custom?.[n] ?? ""}
                readOnly={locked}
                maxLength={255}
                autoComplete="off"
                hint={customHint}
                onChange={(e) => set("custom", { ...touched.custom, [n]: e.target.value })}
                onBlur={after}
              />
            ))}
          </div>
        )}
        <TagPicker
          chosen={draft.tags}
          all={tags.data}
          readOnly={locked}
          newTags={draft.new_tags}
          onChange={(ids) => void send({ tags: ids })}
          onRemoveNew={(name) => void send({ new_tags: draft.new_tags.filter((n) => n !== name) })}
        />
      </div>

      <div className="de-actions">
        {stale && <Notice tone="info">Being read again. This may change.</Notice>}
        {note && <Notice tone="info">{note}</Notice>}
        {problem?.size && <p className="field-error">Needs a size. See Size above.</p>}
        {state === "save_failed" && draft.problem && <Notice tone="error">{draft.problem}</Notice>}
        {state === "saving" && draft.problem && <Notice tone="info">{draft.problem}</Notice>}
        {!locked && !draft.target_id && !picker && <DuplicateNotice duplicates={draft.duplicates} busy={busy} onDifferent={() => void different()} onAddPhotos={(m) => setPicker({ suggested: { id: m.id, name: m.name, place: "", url: m.url }, from: "notice" })} />}
        {!locked && draft.target_id && (
          <div className="row">
            <Button data-opener="choose" busy={busy} onClick={() => setPicker({ from: "choose" })}>Choose another item</Button>
            <Button busy={busy} onClick={() => void aimNew()}>Add it as a new item instead</Button>
          </div>
        )}
        {!locked && !draft.target_id && state === "ready" && !picker && <Button data-opener="add" onClick={() => setPicker({ from: "add" })}>Add to an item in Homebox</Button>}
        {!locked && picker && (
          <ItemPicker search={(q, signal) => api.findItems(sessionId, q, signal)} collectionId={collectionId} quantity={draft.quantity} suggested={picker.suggested} onPick={(item, add) => aim(item, add)} onClose={() => closePicker(picker.from)} />
        )}
        {state === "saved" && draft.homebox_url && (
          <a className="btn" href={draft.homebox_url} target="_blank" rel="noopener noreferrer">Open in Homebox</a>
        )}
        {state === "saved" && draft.can_undo && (
          <>
            <Button busy={undoing.busy === draft.id} onClick={() => void undoing.undo(draft)}>Undo</Button>
            {undoing.problem && <p className="field-error" role="alert">{undoing.problem}</p>}
            {undoing.dialog}
          </>
        )}
        {(state === "ready" || draft.correcting) && <CorrectBox draft={draft} onSend={correct} />}
        {state === "approved" && <p className="muted" role="status" aria-live={approvedHere ? "polite" : "off"}>Approved. Not saved yet.</p>}
        <div className="row">
          {state === "ready" && (
            <>
              <Button variant="primary" busy={busy} onClick={() => void act("approve")}>Approve</Button>
              <Button busy={busy} onClick={() => void act("skip")}>Skip</Button>
              {!draft.correcting && <Button busy={busy} onClick={() => void splitOff()}>Split off one</Button>}
            </>
          )}
          {(state === "approved" || state === "skipped" || state === "save_failed" || state === "saving") && <Button busy={busy} onClick={() => void act("reopen")}>Reopen</Button>}
        </div>
        {otherProblem && <p className="field-error" role="alert">{otherProblem}</p>}
      </div>
    </article>
  );
}
