import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import type { Proposal, TidyApproveIn, TidyField, TidyItem, UndoChange } from "../api/types.ts";
import { newId } from "../capture/outbox.ts";
import { useOnline } from "../lib/useOnline.ts";
import { Button } from "./Button.tsx";
import { FieldDiff } from "./FieldDiff.tsx";
import { Film } from "./Film.tsx";
import { UndoDialog } from "./UndoDialog.tsx";

type Plain = Exclude<TidyField, "tags" | "place">;
interface Ticks {
  fields: Plain[];
  tags: string[];
  place: boolean;
}
const NONE: Ticks = { fields: [], tags: [], place: false };
const LABEL: Record<TidyField, string> = { name: "Name", description: "Description", manufacturer: "Maker", model_number: "Model", notes: "Notes", tags: "Tags", place: "Place" };
const PLAIN = new Set<TidyField>(["name", "description", "manufacturer", "model_number", "notes"]);
const SHOWN = 3;
const nothing = (t: Ticks) => t.fields.length === 0 && t.tags.length === 0 && !t.place;
const toggle = <T,>(list: T[], v: T, on: boolean) => (on ? [...list.filter((x) => x !== v), v] : list.filter((x) => x !== v));
const STATE: Record<string, string> = { queued: "Waiting its turn.", suggesting: "Looking at it…", saving: "Saving to Homebox…", undone: "Undone.", dismissed: "Set aside for now.", none: "Nothing to suggest.", failed: "Couldn't be looked at.", gone: "No longer in Homebox." };

function One({ tid, item, index, onDone }: { tid: string; item: TidyItem; index: number; onDone: (made: TidyItem) => void }) {
  const online = useOnline();
  const [ticks, setTicks] = useState<Ticks>(NONE);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [ask, setAsk] = useState<UndoChange[] | null>(null);
  const [request, setRequest] = useState<string | null>(null); // one per press, kept until it works
  const off = !online;
  const reached = item.reached;

  async function act(run: () => Promise<TidyItem>) {
    if (busy || off) return;
    setBusy(true);
    setProblem(null);
    try {
      onDone(await run());
      setTicks(NONE);
      setRequest(null);
      setAsk(null);
    } catch (e) {
      if (e instanceof ApiError && e.code === "item_changed") setAsk((e.changes ?? []).map((c) => (typeof c === "string" ? { field: c, saved: undefined, now: undefined } : c)));
      else {
        setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
        if (e instanceof ApiError && e.status !== 0) setRequest(null);
        if (e instanceof ApiError && e.code === "reached") await reread();
      }
    }
    setBusy(false);
  }
  async function reread() {
    try {
      onDone(await api.tidyItem(tid, item.id)); // the row was let go with a new revision, and may now show `reached`
    } catch {
      /* the problem shown is enough */
    }
  }
  async function mark() {
    if (busy || off) return;
    setBusy(true);
    setProblem(null);
    try {
      onDone(await api.confirmTidyItem(tid, item.id, item.revision));
    } catch (e) {
      setProblem(e instanceof ApiError && e.code === "item_changed" ? "Homebox doesn't hold this change after all. Have another look." : e instanceof Error ? e.message : "That didn't work. Try again.");
      if (e instanceof ApiError && e.status === 409) await reread();
    }
    setBusy(false);
  }
  function save() {
    if (nothing(ticks)) return;
    const id = request ?? newId();
    setRequest(id);
    const body: TidyApproveIn = { revision: item.revision, request_id: id, fields: ticks.fields, tags: ticks.tags, place: ticks.place };
    void act(() => api.approveTidyItem(tid, item.id, body));
  }
  const set = (t: Partial<Ticks>) => setTicks({ ...ticks, ...t });

  return (
    <li className="tidy-card">
      <Film small frame={String(index + 1)} label={item.state} aria-labelledby={`${item.id}-h`}>
        <h3 id={`${item.id}-h`}>{item.name}</h3>
        {item.state === "ready" ? (
          <>
            {reached && <p className="state" role="status">This change reached Homebox, but the reply was lost.</p>}
            {item.suggestions.filter((s) => PLAIN.has(s.field)).map((s) => (
              <FieldDiff
                key={s.field}
                id={`${item.id}-${s.field}`}
                label={LABEL[s.field]}
                now={s.now}
                suggested={s.value}
                reason={s.reason}
                checked={ticks.fields.includes(s.field as Plain)}
                changed={s.changed}
                disabled={off || reached}
                onChange={(on) => set({ fields: toggle(ticks.fields, s.field as Plain, on) })}
              />
            ))}
            {item.tags.length > 0 && (
              <fieldset className="fd fd-tags">
                <legend>Tags</legend>
                <ul className="tag-list">
                  {item.tags.map((t) => (
                    <li key={t.name}>
                      <label className="tag-choice">
                        <input type="checkbox" checked={ticks.tags.includes(t.name)} disabled={off || reached} onChange={(e) => set({ tags: toggle(ticks.tags, t.name, e.target.checked) })} />
                        <span>{t.name}</span>
                        {t.new && <span className="tag">new</span>}
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            )}
            {item.place && (
              <FieldDiff
                id={`${item.id}-place`}
                label="Place"
                now={item.place.now.join(" › ")}
                suggested={item.place.path.join(" › ")}
                reason={item.place.reason}
                note="Ticking moves the item."
                checked={ticks.place}
                changed={item.place.changed}
                disabled={off || reached}
                onChange={(on) => set({ place: on })}
              />
            )}
            <div className="row">
              {reached ? (
                <Button variant="primary" busy={busy} unavailable={off} onClick={() => void mark()}>Mark as saved</Button>
              ) : (
                <Button variant="primary" busy={busy} unavailable={off || nothing(ticks)} onClick={save}>Save ticked</Button>
              )}
              <Button busy={busy} unavailable={off} onClick={() => void act(() => api.dismissTidyItem(tid, item.id, item.revision))}>Not now</Button>
            </div>
          </>
        ) : item.state === "saved" ? (
          <>
            <p className="tidy-saved"><span aria-hidden="true">✓</span> Saved{item.applied.length > 0 && <>: {item.applied.map((f) => LABEL[f].toLowerCase()).join(", ")}</>}</p>
            <div className="row"><Button busy={busy} unavailable={off} onClick={() => void act(() => api.undoTidyItem(tid, item.id, item.revision))}>Undo</Button></div>
          </>
        ) : (
          <p className="state">{STATE[item.state] ?? ""}</p>
        )}
        {(problem || item.problem) && <p className={problem ? "field-error" : "state-problem"} role={problem ? "alert" : undefined}>{problem ?? item.problem}</p>}
      </Film>
      {ask && <UndoDialog name={item.name} changes={ask} busy={busy} verb="Undo anyway" onDelete={() => void act(() => api.undoTidyItem(tid, item.id, item.revision, true))} onKeep={() => setAsk(null)} />}
    </li>
  );
}

/** What a chat suggests, nothing ticked. Saving goes through the same approval as Tidy; the full review is one link away. */
export function ProposalCard({ proposal, chatId }: { proposal: Proposal; chatId: string }) {
  const client = useQueryClient();
  const [all, setAll] = useState(false);
  const [made, setMade] = useState<Record<string, TidyItem>>({});
  const items = proposal.items.map((i) => (made[i.id] && made[i.id].revision >= i.revision ? made[i.id] : i));
  const shown = all ? items : items.slice(0, SHOWN);
  return (
    <section className="ask-proposal" aria-label="Suggested changes">
      <p className="ask-propose-lede">Suggested changes. Nothing is saved until you tick it and save.</p>
      {proposal.skipped.length > 0 && <p className="ask-skip">Left out: {proposal.skipped.join(", ")}. Already in another tidy you have open.</p>}
      <ul className="tidy-cards">
        {shown.map((i, n) => (
          <One
            key={i.id}
            tid={proposal.tidy_id}
            item={i}
            index={n}
            onDone={(m) => {
              setMade((old) => ({ ...old, [m.id]: m }));
              void client.invalidateQueries({ queryKey: ["chat", chatId] });
              void client.invalidateQueries({ queryKey: ["tidies"] });
            }}
          />
        ))}
      </ul>
      {items.length > SHOWN && !all && <Button onClick={() => setAll(true)}>Show all {items.length}</Button>}
      <Link className="tidy-open" to={`/tidy/${proposal.tidy_id}`}>Review in Tidy<span className="sr-only"> (opens the full review)</span></Link>
    </section>
  );
}
