import { useQueries, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { useAiStatus, useTidy } from "../api/query.ts";
import type { TidyApproveIn, TidyField, TidyItem, UndoChange } from "../api/types.ts";
import { newId } from "../capture/outbox.ts";
import { AiPause } from "../components/AiPause.tsx";
import { Button } from "../components/Button.tsx";
import { FieldDiff } from "../components/FieldDiff.tsx";
import { Film } from "../components/Film.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { UndoDialog } from "../components/UndoDialog.tsx";
import { WhatsSent } from "../components/WhatsSent.tsx";
import { useOnline } from "../lib/useOnline.ts";

type Plain = Exclude<TidyField, "tags" | "place">;
interface Ticks {
  fields: Plain[];
  tags: string[];
  place: boolean;
}
const NONE: Ticks = { fields: [], tags: [], place: false };
const LABEL: Record<TidyField, string> = { name: "Name", description: "Description", manufacturer: "Maker", model_number: "Model", notes: "Notes", tags: "Tags", place: "Place" };
const PLAIN = new Set<TidyField>(["name", "description", "manufacturer", "model_number", "notes"]);
const LASTING = new Set(["ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported"]);
const WAITING: Record<string, string> = { queued: "Waiting its turn.", suggesting: "Looking at it…", saving: "Saving to Homebox…" };
const path = (p: string[]) => p.join(" › ");
const changed = (i: TidyItem) => i.suggestions.some((s) => s.changed) || !!i.place?.changed;

/** What the server's sure rule allows, which is only ever an empty field and an existing tag. */
const sureTicks = (i: TidyItem): Ticks => ({
  fields: i.suggestions.filter((s) => s.sure && s.fills && !s.changed && PLAIN.has(s.field)).map((s) => s.field as Plain),
  tags: i.tags.filter((t) => t.sure && !t.new && t.id).map((t) => t.name),
  place: false,
});
const nothing = (t: Ticks) => t.fields.length === 0 && t.tags.length === 0 && !t.place;
const toggle = <T,>(list: T[], v: T, on: boolean) => (on ? [...list.filter((x) => x !== v), v] : list.filter((x) => x !== v));

function Card({
  tid,
  item,
  fresh,
  index,
  chat,
  ticks,
  off,
  onTicks,
  onItem,
  onStale,
  onReread,
}: {
  tid: string;
  item: TidyItem;
  /** Read from Homebox just now: the stored copy doesn't know what changed there. */
  fresh: TidyItem | undefined;
  index: number;
  /** The tidy came from chat: its suggestions can't be asked for again. */
  chat: boolean;
  ticks: Ticks;
  off: boolean;
  onTicks: (t: Ticks) => void;
  onItem: (made: TidyItem) => void;
  onStale: () => void;
  onReread: () => void;
}) {
  const head = useRef<HTMLHeadingElement>(null);
  const request = useRef<string | null>(null); // one per press, kept until it works
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [ask, setAsk] = useState<UndoChange[] | null>(null);
  const view = item.state === "ready" ? fresh : item;
  const focus = () => setTimeout(() => head.current?.focus(), 0);

  async function act(run: () => Promise<TidyItem>, after?: () => void) {
    if (busy || off) return;
    setBusy(true);
    setProblem(null);
    try {
      onItem(await run());
      after?.();
      focus();
    } catch (e) {
      if (e instanceof ApiError && e.code === "item_changed") setAsk((e.changes ?? []).map((c) => (typeof c === "string" ? { field: c, saved: undefined, now: undefined } : c)));
      else {
        setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
        if (e instanceof ApiError && e.status === 409) {
          request.current = null;
          onStale();
        }
        else if (e instanceof ApiError && e.status !== 0) {
          // The server answered and let the item go with a new revision: ask afresh, keep the ticks.
          request.current = null;
          onReread();
        }
      }
    }
    setBusy(false);
  }
  const save = () => {
    if (!view || nothing(ticks)) return;
    request.current ??= newId();
    const body: TidyApproveIn = { revision: view.revision, request_id: request.current, fields: ticks.fields, tags: ticks.tags, place: ticks.place };
    void act(() => api.approveTidyItem(tid, item.id, body), () => (request.current = null));
  };
  const undo = (anyway: boolean) =>
    void act(
      () => api.undoTidyItem(tid, item.id, item.revision, anyway),
      () => setAsk(null),
    );

  async function mark() {
    if (busy || off) return;
    setBusy(true);
    setProblem(null);
    try {
      onItem(await api.confirmTidyItem(tid, item.id, item.revision));
      focus();
    } catch (e) {
      setProblem(e instanceof ApiError && e.code === "item_changed" ? "Homebox doesn't hold this change after all. Have another look." : e instanceof Error ? e.message : "That didn't work. Try again.");
      if (e instanceof ApiError && e.status === 409) onStale();
    }
    setBusy(false);
  }

  const body = () => {
    if (item.state === "ready") {
      if (!view) return <p className="state" role="status">Checking it in Homebox…</p>;
      const set = (t: Partial<Ticks>) => onTicks({ ...ticks, ...t });
      const reached = view.reached;
      return (
        <>
          {reached && <p className="state" role="status">This change reached Homebox, but the reply was lost.</p>}
          {view.suggestions.filter((s) => PLAIN.has(s.field)).map((s) => (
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
          {view.tags.length > 0 && (
            <fieldset className="fd fd-tags">
              <legend>Tags</legend>
              <ul className="tag-list">
                {view.tags.map((t) => (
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
          {view.place && (
            <FieldDiff
              id={`${item.id}-place`}
              label="Place"
              now={path(view.place.now)}
              suggested={path(view.place.path)}
              reason={view.place.reason}
              note="Ticking moves the item."
              checked={ticks.place}
              changed={view.place.changed}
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
            {!item.reached && <Button busy={busy} unavailable={off} onClick={() => void act(() => api.dismissTidyItem(tid, item.id, item.revision))}>Not now</Button>}
            {!chat && !item.reached && changed(view) && <Button busy={busy} unavailable={off} onClick={() => void act(() => api.tidyAgain(tid, item.id, item.revision))}>Suggest again</Button>}
          </div>
        </>
      );
    }
    if (item.state === "saved")
      return (
        <>
          <p className="tidy-saved"><span aria-hidden="true">✓</span> Saved{item.applied.length > 0 && <>: {item.applied.map((f) => LABEL[f].toLowerCase()).join(", ")}</>}</p>
          <div className="row"><Button busy={busy} unavailable={off} onClick={() => void act(() => api.undoTidyItem(tid, item.id, item.revision))}>Undo</Button></div>
        </>
      );
    const again = item.state === "none" || item.state === "failed" || item.state === "dismissed";
    return (
      <>
        <p className="state">
          {WAITING[item.state] ?? (item.state === "undone" ? "Undone." : item.state === "dismissed" ? "Set aside for now." : item.state === "none" ? "Nothing to suggest." : item.state === "failed" ? "Couldn't be looked at." : item.state === "gone" ? "No longer in Homebox." : "")}
        </p>
        {item.superseded && <p className="state" role="status">This item was tidied and saved again since. Look at the newer save.</p>}
        {item.reached && <div className="row"><Button variant="primary" busy={busy} unavailable={off} onClick={() => void mark()}>Mark as saved</Button></div>}
        {again && !chat && !item.reached && <div className="row"><Button busy={busy} unavailable={off} onClick={() => void act(() => api.tidyAgain(tid, item.id, item.revision))}>Suggest again</Button></div>}
      </>
    );
  };

  return (
    <li className="tidy-card">
      <Film small frame={String(index + 1)} label={item.state} aria-labelledby={`${item.id}-h`}>
        <h3 id={`${item.id}-h`} ref={head} tabIndex={-1}>{item.name}</h3>
        {item.url && <a className="tidy-open" href={item.url} target="_blank" rel="noreferrer noopener">Open in Homebox<span className="sr-only"> (new tab)</span></a>}
        {body()}
        {(problem || item.problem) && (
          <p className={problem ? "field-error" : "state-problem"} role={problem ? "alert" : "status"} aria-label={problem ? undefined : "Note"}>{problem ?? item.problem}</p>
        )}
      </Film>
      {ask && (
        <UndoDialog name={item.name} changes={ask} busy={busy} verb="Undo anyway" onDelete={() => undo(true)} onKeep={() => setAsk(null)} />
      )}
    </li>
  );
}

const CLEARED_MS = 8000;

export function TidyRun({ admin = false }: { admin?: boolean }) {
  const { tidyId = "" } = useParams();
  const client = useQueryClient();
  const q = useTidy(tidyId);
  const online = useOnline();
  const waitingNow = (q.data?.items ?? []).some((i) => i.state === "queued" || i.state === "suggesting"); // learns of a pause that comes while waiting
  const pause = useAiStatus(waitingNow).data?.paused ?? null;
  const [ticks, setTicks] = useState<Record<string, Ticks>>({});
  const head = useRef<HTMLHeadingElement>(null);
  const items = q.data?.items ?? [];
  const ready = items.filter((i) => i.state === "ready");
  const waiting = items.filter((i) => i.state === "queued" || i.state === "suggesting");
  const key = (i: TidyItem) => i.id; // ticks follow the item across revisions; an answer from the server clears them

  const reads = useQueries({
    queries: ready.map((i) => ({ queryKey: ["tidy-item", tidyId, i.id, i.revision], queryFn: () => api.tidyItem(tidyId, i.id) })),
  });
  // Items reread after a server error: once the new read arrives, ticks that no longer hold are dropped.
  const afterError = useRef<Record<string, number>>({});
  const [cleared, setCleared] = useState<string | null>(null);
  const fresh = new Map<string, TidyItem>();
  ready.forEach((i, n) => {
    const d = reads[n]?.data;
    if (d) fresh.set(i.id, d);
  });
  const arrived = ready.map((i) => (fresh.get(i.id)?.revision ?? 0) > (afterError.current[i.id] ?? Infinity)).join();
  useEffect(() => {
    const gone: Record<string, Ticks> = {};
    let changedN = 0;
    let goneN = 0;
    for (const i of ready) {
      const f = fresh.get(i.id);
      const was = afterError.current[i.id];
      if (!f || was === undefined || f.revision <= was) continue;
      delete afterError.current[i.id];
      const had = ticks[key(i)];
      if (!had) continue;
      const next: Ticks = { fields: [], tags: [], place: false };
      for (const field of had.fields) {
        const s = f.suggestions.find((x) => x.field === field);
        if (!s) goneN++;
        else if (s.changed) changedN++;
        else next.fields.push(field);
      }
      for (const name of had.tags) {
        if (f.tags.some((t) => t.name === name)) next.tags.push(name);
        else goneN++;
      }
      if (had.place) {
        if (!f.place) goneN++;
        else if (f.place.changed) changedN++;
        else next.place = true;
      }
      gone[key(i)] = next;
    }
    if (Object.keys(gone).length === 0) return;
    setTicks((old) => ({ ...old, ...gone }));
    const total = changedN + goneN;
    if (total > 0) {
      const why = [changedN && `${changedN === total ? "" : `${changedN} `}changed in Homebox`, goneN && `${goneN === total ? "" : `${goneN} `}no longer suggested`].filter(Boolean).join(", ");
      setCleared(`${total} ${total === 1 ? "tick" : "ticks"} cleared: ${why}.`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [arrived]);
  // The note about cleared ticks goes at the next tick change, or after 8 s.
  useEffect(() => {
    if (!cleared) return;
    const t = setTimeout(() => setCleared(null), CLEARED_MS);
    return () => clearTimeout(t);
  }, [cleared]);
  const failedRead = reads.find((r) => r.isError)?.error;

  const phase = !q.data ? "loading" : waiting.length > 0 ? "working" : ready.length > 0 ? "ready" : "done";
  // Focus moves on the first load and when everything is done, never while someone is ticking.
  const was = useRef("loading");
  useEffect(() => {
    const before = was.current;
    was.current = phase;
    if (phase === "loading" || (before !== "loading" && phase !== "done")) return;
    const t = setTimeout(() => head.current?.focus(), 0);
    return () => clearTimeout(t);
  }, [phase]);

  const put = (made: TidyItem) => {
    setTicks((t) => Object.fromEntries(Object.entries(t).filter(([k]) => k !== made.id)));
    client.setQueryData<typeof q.data>(["tidy", tidyId], (old) => old && { ...old, items: old.items.map((i) => (i.id === made.id ? made : i)) });
    void client.invalidateQueries({ queryKey: ["tidies"] });
  };
  const reread = (i: TidyItem) => {
    afterError.current[i.id] = i.revision;
    void client.invalidateQueries({ queryKey: ["tidy", tidyId] });
    void client.invalidateQueries({ queryKey: ["tidy-item", tidyId, i.id] });
  };
  const stale = (i: TidyItem) => {
    setTicks((t) => Object.fromEntries(Object.entries(t).filter(([k]) => k !== key(i))));
    void client.invalidateQueries({ queryKey: ["tidy", tidyId] });
    void client.invalidateQueries({ queryKey: ["tidy-item", tidyId, i.id] });
  };
  const tickSure = () => {
    setCleared(null);
    setTicks((old) => {
      const next = { ...old };
      for (const i of ready) {
        const f = fresh.get(i.id);
        if (!f || f.reached) continue;
        const sure = sureTicks(f);
        const had = old[key(i)] ?? NONE;
        next[key(i)] = { fields: [...new Set([...had.fields, ...sure.fields])], tags: [...new Set([...had.tags, ...sure.tags])], place: had.place };
      }
      return next;
    });
  };

  const off = !online;
  const count = ready.reduce((n, i) => n + (nothing(ticks[key(i)] ?? NONE) ? 0 : 1), 0);
  const heading = phase === "working" ? "Looking at your items" : phase === "ready" ? "Suggestions" : "All done";
  const held = !!pause && LASTING.has(pause.reason);

  return (
    <div className="page tidy-run">
      <div className="page-head">
        <p><Link to="/tidy">Back to Tidy</Link></p>
        <h1>Tidy</h1>
        {q.data?.origin === "chat" && <p><span className="tag">From chat</span></p>}
        <p className="lede">Tick what to keep, then save. Nothing is changed in Homebox until you do.</p>
        <p><WhatsSent /></p>
      </div>

      {q.isError && <Problem error={q.error} onRetry={() => void q.refetch()} />}
      {!q.data && !q.isError && <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>}
      {pause && (held || waiting.length > 0) && <AiPause pause={pause} admin={admin} />}
      {off && <Notice>Tidy needs a connection.</Notice>}
      {failedRead && <Notice tone="error">{failedRead.message}</Notice>}

      {q.data && (
        <section aria-label="Results" className="tidy-results">
          <h2 ref={head} tabIndex={-1}>{heading}</h2>
          <p className="state" role="status" aria-label="Progress">
            {ready.length} ready to look at{waiting.length > 0 && `, ${waiting.length} still waiting`}
          </p>
          {ready.length > 0 && (
            <div className="tidy-bar">
              {q.data.origin !== "chat" && (
                <Button variant="primary" unavailable={off || fresh.size === 0} onClick={tickSure}>Tick all sure</Button>
              )}
              <p role="status" aria-label="Ticked">{count} {count === 1 ? "item" : "items"} with something ticked{cleared && ` ${cleared}`}</p>
            </div>
          )}
          <ul className="tidy-cards">
            {items.map((i, n) => (
              <Card
                key={i.id}
                tid={tidyId}
                item={i}
                fresh={fresh.get(i.id)}
                index={n}
                chat={q.data.origin === "chat"}
                ticks={ticks[key(i)] ?? NONE}
                off={off}
                onTicks={(t) => {
                  setCleared(null);
                  setTicks((old) => ({ ...old, [key(i)]: t }));
                }}
                onItem={put}
                onStale={() => stale(i)}
                onReread={() => reread(i)}
              />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
