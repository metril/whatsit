import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { resultsPending, undoWindow, useAiStatus, useDrafts, useSession } from "../api/query.ts";
import type { AiMode, Draft, Group, Photo, User } from "../api/types.ts";
import { loadPrefs, savePrefs } from "../capture/shoot.ts";
import { AiBanner } from "../components/AiBanner.tsx";
import { DraftEditor } from "../components/DraftEditor.tsx";
import { AiModeSwitch } from "../components/AiModeSwitch.tsx";
import { AutoSaveSwitch } from "../components/AutoSaveSwitch.tsx";
import { AutoSavedList } from "../components/AutoSavedList.tsx";
import { SaveBar } from "../components/SaveBar.tsx";
import { MergeBar } from "../components/MergeBar.tsx";
import { SureBar } from "../components/SureBar.tsx";
import { Button } from "../components/Button.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Frame } from "../components/Frame.tsx";
import { BoxedPicture, Details, FrameResult } from "../components/FrameResult.tsx";
import { HandFill } from "../components/HandFill.tsx";
import { PhotoViewer } from "../components/PhotoViewer.tsx";
import type { Shown } from "../components/PhotoViewer.tsx";
import { Notice } from "../components/Notice.tsx";
import { PlacePicker } from "../components/PlacePicker.tsx";
import type { PickedPlace } from "../components/PlacePicker.tsx";
import { readCount, recentSizes } from "../lib/aiText.ts";
import { showPath } from "../lib/places.ts";

const WIDE = "(min-width: 900px)";
function useWide() {
  const [wide, setWide] = useState(() => window.matchMedia?.(WIDE).matches ?? false);
  useEffect(() => {
    const m = window.matchMedia?.(WIDE);
    if (!m) return;
    const on = () => setWide(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return wide;
}

const placeOf = (g: Group) => (g.place_path.length > 0 ? showPath(g.place_path) : null);
const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** What went wrong reading the session, in words, and what can be done about it. */
function Trouble({ error, hasData, onRetry }: { error: Error; hasData: boolean; onRetry: () => void }) {
  const e = error instanceof ApiError ? error : null;
  let text = error.message;
  let extra: ReactNode = null;
  if (e?.status === 0) text = hasData ? "No signal. What you see may be out of date; it updates by itself when the signal is back." : "No signal, so this can't be shown. Photos already taken are safe.";
  else if (e?.code === "homebox_reconnect") {
    text = "Homebox no longer accepts your key, so this can't be shown.";
    extra = <Link to="/connections">Reconnect Homebox</Link>;
  } else if (e?.code === "homebox_unavailable") text = "whatsit can't reach Homebox right now. What you see may be out of date.";
  else if (e?.status === 404) {
    text = "That contact sheet isn't here. It may belong to someone else.";
    extra = <Link to="/">Back to Home</Link>;
  }
  return (
    <div className="problem">
      <Notice tone={hasData ? "info" : "error"}>{text}</Notice>
      <div className="row">
        {e?.status !== 404 && <Button onClick={onRetry}>Try again</Button>}
        {extra}
      </div>
    </div>
  );
}

export function Sheet({ user }: { user: User }) {
  const { sessionId = "" } = useParams();
  const client = useQueryClient();
  const navigate = useNavigate();
  const q = useSession(sessionId);
  // What the AI found is a request of its own: the photos above never wait for it.
  const results = useDrafts(sessionId, { finished: q.data?.finished });
  const status = useAiStatus(!q.data?.finished || resultsPending(results.data));
  const wide = useWide();
  const [picked, setPicked] = useState<string | null>(null); // the selected item's group id
  const [viewingId, setViewingId] = useState<string | null>(null); // the photo, not its place in the list: a poll can add photos before it
  const [gone, setGone] = useState<Set<string>>(new Set()); // removed here, hidden at once
  const [undo, setUndo] = useState<Photo[]>([]);
  const [undoFailed, setUndoFailed] = useState<Set<string>>(new Set());
  const [moving, setMoving] = useState<{ group: Group } | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [lost, setLost] = useState<string[]>([]); // changes an editor could not send as it closed: said here, where they outlive it
  const guards = useRef(new Map<string, () => boolean>());
  const guard = useCallback((id: string, check: (() => boolean) | null) => {
    if (check) guards.current.set(id, check);
    else guards.current.delete(id);
  }, []);
  const onLost = useCallback((m: string) => setLost((l) => (l.includes(m) ? l : [...l, m])), []);
  const [busy, setBusy] = useState(false);
  const [selecting, setSelecting] = useState(false); // choosing items to merge
  const [chosen, setChosen] = useState<string[]>([]); // group ids, in the order they were chosen: the first stays
  const selectButton = useRef<HTMLButtonElement>(null);
  const side = useRef<HTMLElement>(null);
  const [reveal, setReveal] = useState(0); // Review on a wide screen: the editor beside the sheet takes focus once it is there
  const [deleting, setDeleting] = useState<{ problem: string | null; busy: boolean } | null>(null); // the confirm for "Delete shoot"
  const [leaving, setLeaving] = useState(false); // deleted: on the way Home, so a late read says nothing
  const [hand, setHand] = useState<{ group: Group; n: number } | null>(null);
  const openAfterHand = useRef<{ groupId: string; photoId: string } | null>(null); // "Fill in by hand" ends in the editor
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const list = useRef<HTMLOListElement>(null);
  /** The page and the undo bar clear the bottom bars by their real height (one bar or two), kept in --bars-h. */
  const stopBars = useRef(() => {});
  const barsRef = useCallback((el: HTMLDivElement | null) => {
    stopBars.current();
    const root = document.documentElement.style;
    stopBars.current = () => root.removeProperty("--bars-h");
    if (!el) return;
    const set = () => root.setProperty("--bars-h", `${el.offsetHeight}px`);
    set();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(set);
    watch.observe(el);
    stopBars.current = () => {
      watch.disconnect();
      root.removeProperty("--bars-h");
    };
  }, []);
  useEffect(() => {
    const all = timers.current;
    return () => all.forEach((t) => clearTimeout(t));
  }, []);

  const session = q.data;
  const groups = useMemo(
    () => (session?.groups ?? []).map((g) => ({ ...g, photos: g.photos.filter((p) => !gone.has(p.id)) })).filter((g) => g.photos.length > 0),
    [session, gone],
  );
  const shown: Shown[] = useMemo(
    () => groups.flatMap((g, i) => g.photos.map((photo, k) => ({ photo, item: i + 1, nth: k + 1, of: g.photos.length, place: placeOf(g) }))),
    [groups],
  );
  const byGroup = useMemo(() => {
    const all = new Map<string, Draft[]>();
    for (const d of results.data?.drafts ?? []) all.set(d.group_id, [...(all.get(d.group_id) ?? []), d]);
    return all;
  }, [results.data]);
  const canRead = status.data?.on === true;
  const current = Math.max(0, groups.findIndex((g) => g.id === picked));
  const selected = groups[current];
  const count = shown.length;
  const found = viewingId === null ? -1 : shown.findIndex((x) => x.photo.id === viewingId);
  const viewing = found >= 0 ? found : null;
  const setViewing = (i: number | null) => setViewingId(i === null ? null : (shown[i]?.photo.id ?? null));

  // After the viewer closes, focus goes back to the frame that is selected now, not the one that opened it.
  const wasViewing = useRef(false);
  useEffect(() => {
    if (viewing === null && wasViewing.current) list.current?.querySelector<HTMLElement>(`[data-frame="${current + 1}"]`)?.focus();
    wasViewing.current = viewing !== null;
  }, [viewing, current]);

  useEffect(() => {
    if (reveal === 0) return;
    side.current?.focus();
    side.current?.scrollIntoView?.({ block: "nearest" });
  }, [reveal]);

  function onGridKey(e: KeyboardEvent) {
    const frames = [...(list.current?.querySelectorAll<HTMLElement>("[data-frame]") ?? [])];
    if (frames.length === 0) return;
    const at = Math.max(0, frames.findIndex((f) => f === document.activeElement));
    const top = frames[0].offsetTop;
    const cols = Math.max(1, frames.filter((f) => f.offsetTop === top).length);
    const to: Record<string, number> = { ArrowRight: at + 1, ArrowLeft: at - 1, ArrowDown: at + cols, ArrowUp: at - cols, Home: 0, End: frames.length - 1 };
    if (!(e.key in to)) return;
    e.preventDefault();
    frames[Math.min(frames.length - 1, Math.max(0, to[e.key]))].focus(); // focus selects
  }

  async function remove(photo: Photo) {
    setNote(null);
    setGone((g) => new Set(g).add(photo.id));
    setViewing(null);
    try {
      await api.removePhoto(photo.id);
    } catch (e) {
      setGone((g) => {
        const next = new Set(g);
        next.delete(photo.id);
        return next;
      });
      return setNote(e instanceof Error ? `That photo wasn't removed. ${e.message}` : "That photo wasn't removed.");
    }
    setUndo((u) => [...u, photo]);
    timers.current.set(
      photo.id,
      setTimeout(() => {
        timers.current.delete(photo.id);
        setUndo((u) => u.filter((x) => x.id !== photo.id));
      }, undoWindow.ms),
    );
    void client.invalidateQueries({ queryKey: ["session", sessionId] });
  }
  async function bringBack(photo: Photo) {
    clearTimeout(timers.current.get(photo.id)); // while it is being tried, it is not timed out
    timers.current.delete(photo.id);
    setUndoFailed((f) => {
      const next = new Set(f);
      next.delete(photo.id);
      return next;
    });
    try {
      await api.restorePhoto(photo.id);
    } catch {
      setUndoFailed((f) => new Set(f).add(photo.id)); // stays, with its button, until it works
      return;
    }
    setUndo((u) => u.filter((x) => x.id !== photo.id));
    setGone((g) => {
      const next = new Set(g);
      next.delete(photo.id);
      return next;
    });
    void client.invalidateQueries({ queryKey: ["session", sessionId] });
  }
  async function move(p: PickedPlace | null) {
    const target = moving?.group;
    setMoving(null);
    if (!target) return;
    setNote(null);
    try {
      await api.moveGroup(sessionId, target.id, { place_id: p?.id ?? null, place_path: p?.path ?? [] });
    } catch (e) {
      setNote(e instanceof Error ? `It wasn't moved. ${e.message}` : "It wasn't moved.");
    }
    void client.invalidateQueries({ queryKey: ["session", sessionId] });
  }
  const refreshResults = () => {
    void client.invalidateQueries({ queryKey: ["drafts", sessionId] });
    void client.invalidateQueries({ queryKey: ["ai-status"] });
  };
  async function ask(run: () => Promise<void>) {
    setNote(null);
    try {
      await run();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    refreshResults();
  }
  async function saveByHand(group: Group, name: string, quantity: number) {
    await api.handDraft(group.id, { name, quantity });
    await client.invalidateQueries({ queryKey: ["drafts", sessionId] });
    openAfterHand.current = { groupId: group.id, photoId: group.photos[0].id };
  }
  function closeHand() {
    setHand(null);
    const next = openAfterHand.current;
    openAfterHand.current = null;
    if (!next) return;
    setPicked(next.groupId); // wide: the editor is beside the sheet already; phone: it opens
    if (!wide) setViewingId(next.photoId);
  }
  async function saveAll() {
    await api.saveSession(sessionId);
    refreshResults();
  }
  async function setAutoSave(on: boolean) {
    client.setQueryData(["session", sessionId], await api.setAutoSave(sessionId, on));
  }
  async function setAiMode(mode: AiMode) {
    client.setQueryData(["session", sessionId], await api.setAiMode(sessionId, mode));
    refreshResults(); // going back to continuous lets the held photos be read
  }
  async function approveSure() {
    try {
      return await api.approveSure(sessionId);
    } finally {
      refreshResults(); // the server decided which were sure: show what it did
    }
  }
  /** The item a frame stands for in a merge: the first one it shows. Only open ones can be merged. */
  const mergeable = (g: Group) => {
    const d = byGroup.get(g.id)?.[0];
    return d && d.state === "ready" && !d.correcting ? d : undefined;
  };
  function endSelecting() {
    setSelecting(false);
    setChosen([]);
    setTimeout(() => (selectButton.current ?? list.current?.querySelector<HTMLElement>("[data-frame]"))?.focus());
  }
  async function merge(picks: Draft[]) {
    const [keep, ...others] = picks;
    try {
      await api.merge(sessionId, { keep: { id: keep.id, revision: keep.revision }, others: others.map((d) => ({ id: d.id, revision: d.revision })) });
    } finally {
      refreshResults(); // a refusal means someone changed one of them: show theirs
    }
    endSelecting();
  }
  function retake(s: Shown) {
    const g = groups.find((x) => x.photos.some((p) => p.id === s.photo.id));
    if (!g || !session) return;
    // The shoot screen puts the photo in this item, in its place.
    savePrefs(user.id, { collectionId: session.collection.id, placeId: g.place_id, placePath: g.place_path });
    navigate(`/shoot/${session.id}?group=${encodeURIComponent(g.id)}&replaces=${encodeURIComponent(s.photo.id)}`);
  }
  async function finish(finished: boolean) {
    setBusy(true);
    setNote(null);
    try {
      client.setQueryData(["session", sessionId], await api.finishSession(sessionId, finished));
      refreshResults(); // Finish releases a batch shoot's held readings: look at them again
    } catch (e) {
      setNote(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  async function deleteShoot() {
    setDeleting({ problem: null, busy: true });
    try {
      await api.deleteSession(sessionId);
    } catch (e) {
      setDeleting({ problem: e instanceof Error ? e.message : "That didn't work. Try again.", busy: false });
      return;
    }
    setLeaving(true);
    setDeleting(null);
    void client.invalidateQueries({ queryKey: ["sessions"] });
    for (const key of ["session", "drafts", "labels"]) client.removeQueries({ queryKey: [key, sessionId] });
    navigate("/", { replace: true });
  }
  function addPhotos() {
    // The shoot screen puts photos in the collection it remembers: make that this session's.
    if (session && loadPrefs(user.id).collectionId !== session.collection.id) savePrefs(user.id, { collectionId: session.collection.id, placeId: null, placePath: [] });
  }

  if (leaving) return <div className="page"><div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div></div>;
  if (!session) {
    return (
      <div className="page">
        <div className="page-head"><h1>Contact sheet</h1></div>
        {q.isError ? <Trouble error={q.error} hasData={false} onRetry={() => void q.refetch()} /> : <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div>}
      </div>
    );
  }

  const ids = groups.map((g) => g.id);
  const { read, total } = readCount(results.data, ids);
  const held = groups.filter((g) => results.data?.groups[g.id]?.state === "held").length;
  const unread = groups.filter((g) => results.data?.groups[g.id]?.state === "unread");
  const resultOf = (g: Group, n: number) => ({
    ai: results.data?.groups[g.id],
    drafts: byGroup.get(g.id) ?? [],
    canRead,
    onRead: () => void ask(() => api.recogniseGroup(g.id)),
    onHand: () => setHand({ group: g, n }),
  });
  const all = results.data?.drafts ?? [];
  const savedCount = all.filter((d) => d.state === "saved").length;
  // What the sheet shows: a draft of an item that is on it. Review goes to the first one, in shooting order, that needs a look.
  const onSheet = all.filter((d) => ids.includes(d.group_id));
  const toReview = groups.flatMap((g) => (byGroup.get(g.id) ?? []).filter((d) => d.state === "ready" && !d.sure && !d.correcting).map(() => g))[0];
  const notSaved = onSheet.filter((d) => d.state === "ready" || d.state === "approved" || d.state === "save_failed").length;
  function review() {
    if (!toReview) return;
    setPicked(toReview.id);
    if (wide) setReveal((n) => n + 1);
    else setViewingId(toReview.photos[0].id);
  }
  const editorsOf = (g: Group, followId?: string) => {
    const stale = results.data?.groups[g.id]?.stale === true;
    const mine = byGroup.get(g.id) ?? [];
    if (mine.length === 0) return undefined;
    return (
      <div className="editors">
        {mine.map((d) => (
          <DraftEditor key={d.id} draft={d} photos={g.photos.filter((p) => p.state === "ready" || p.id === d.photo_id)} sessionId={sessionId} collectionId={session.collection.id} recent={recentSizes(all, d.id)} stale={stale} followId={followId} onLost={onLost} guard={guard} />
        ))}
      </div>
    );
  };
  const movingFor = (s: Shown) => groups.find((g) => g.photos.some((p) => p.id === s.photo.id));
  return (
    <div className="page sheet-page">
      <div className="page-head">
        <h1>Contact sheet</h1>
        <p className="lede">
          {session.collection.name} · {session.created_by} · {when(session.created_at)}
        </p>
        <div className="row">
          <span className="pending-tag">{session.finished ? "Finished" : "Still shooting"}</span>
          {session.finished && notSaved > 0 && <span className="muted">{notSaved} not saved</span>}
          <span className="muted">{count === 0 ? "No photos" : `${count} ${count === 1 ? "photo" : "photos"}, ${groups.length} ${groups.length === 1 ? "item" : "items"}`}</span>
        </div>
        <div className="row">
          <Link className="btn btn-primary" to={`/shoot/${session.id}`} onClick={addPhotos}>Add photos</Link>
          <Button busy={busy} onClick={() => void finish(!session.finished)}>{session.finished ? "Reopen" : "Finish"}</Button>
          {savedCount > 0 && <Link className="btn" to={`/sessions/${session.id}/labels`}>Labels ({savedCount})</Link>}
          <AutoSaveSwitch auto={session.auto_save} onSet={setAutoSave} />
          <AiModeSwitch mode={session.ai_mode} onSet={setAiMode} />
          <Button variant="danger" onClick={() => setDeleting({ problem: null, busy: false })}>Delete shoot</Button>
          {(groups.length > 1 || selecting) && <Button ref={selectButton} onClick={() => (selecting ? endSelecting() : setSelecting(true))}>{selecting ? "Stop selecting" : "Select"}</Button>}
        </div>
      </div>

      <AiBanner
        status={status.data}
        read={read}
        total={total}
        failed={results.isError && !results.data}
        admin={user.is_admin}
        unreadPhotos={unread.reduce((n, g) => n + g.photos.length, 0)}
        unreadGroups={unread.length}
        held={held}
        onReadAll={() => void ask(() => api.recogniseSession(sessionId))}
        onReadHeld={() => void ask(() => api.recogniseSession(sessionId))}
      />
      {selecting && <p className="muted">Only items that are not yet approved can be merged.</p>}
      {q.isError && <Trouble error={q.error} hasData onRetry={() => void q.refetch()} />}
      {note && <Notice tone="error">{note}</Notice>}
      {lost.length > 0 && (
        <Notice tone="error">
          {lost.join(" ")} <Button variant="quiet" onClick={() => setLost([])}>Dismiss</Button>
        </Notice>
      )}

      {groups.length === 0 ? (
        <div className="stack-s sheet-empty">
          <h2>No photos yet</h2>
          <p className="lede">Photos appear here as they are shot, on this page or on a phone.</p>
        </div>
      ) : (
        <div className="sheet-layout" data-editing={(wide && selected && editorsOf(selected) !== undefined) || undefined}>
          <ol className="sheet" aria-label="Items, in the order they were shot" ref={list} onKeyDown={onGridKey}>
            {groups.map((g, i) => (
              <Frame
                key={g.id}
                n={i + 1}
                photo={g.photos[0]}
                extra={g.photos.length - 1}
                place={placeOf(g)}
                selected={i === current}
                tabbable={i === current}
                onSelect={() => setPicked(g.id)}
                openOnClick={!wide}
                polled={q.dataUpdatedAt}
                onOpen={() => setViewing(shown.findIndex((s) => s.photo.id === g.photos[0].id))}
                describedBy={`result-${g.id}`}
                pick={selecting && mergeable(g) ? { checked: chosen.includes(g.id), onChange: () => setChosen((c) => (c.includes(g.id) ? c.filter((x) => x !== g.id) : [...c, g.id])) } : undefined}
                result={<FrameResult id={`result-${g.id}`} {...resultOf(g, i + 1)} />}
              />
            ))}
          </ol>
          {wide && selected && (
            <section className="sheet-side" aria-label={`Item ${current + 1}`} ref={side} tabIndex={-1}>
              <h2>Item {current + 1}</h2>
              <p className={placeOf(selected) ? "" : "muted"}>{placeOf(selected) ?? "No place yet"}</p>
              <Button onClick={() => setMoving({ group: selected })}>Move to another place</Button>
              <Details photos={selected.photos.length} editors={editorsOf(selected)} {...resultOf(selected, current + 1)} />
              {editorsOf(selected) !== undefined ? (
                <div className="row sheet-remove">
                  {selected.photos.map((p, k) => (
                    <Button key={p.id} variant="danger" onClick={() => void remove(p)} aria-label={`Remove photo ${k + 1} of item ${current + 1}`}>Remove photo {selected.photos.length > 1 ? k + 1 : ""}</Button>
                  ))}
                </div>
              ) : selected.photos.map((p, k) => (
                <figure key={p.id} className="sheet-big">
                  <div className="film"><div className="film-body sheet-picture"><BoxedPicture photo={p} drafts={byGroup.get(selected.id) ?? []} polled={q.dataUpdatedAt} size="view" alt={`Item ${current + 1}, photo ${k + 1} of ${selected.photos.length}`} /></div></div>
                  <Button variant="danger" onClick={() => void remove(p)} aria-label={`Remove photo ${k + 1} of item ${current + 1}`}>Remove photo</Button>
                </figure>
              ))}
            </section>
          )}
        </div>
      )}

      <AutoSavedList drafts={all} onUndone={refreshResults} />

      {undo.length > 0 && (
        <div className="undo-bar" role="status">
          {undo.map((p) => (
            <p key={p.id}>
              <span>{undoFailed.has(p.id) ? "That photo wasn't brought back." : "Photo removed."}</span>
              <Button variant="quiet" onClick={() => void bringBack(p)}>{undoFailed.has(p.id) ? "Try again" : "Undo"}</Button>
            </p>
          ))}
        </div>
      )}

      {viewing !== null && shown[viewing] && (
        <PhotoViewer
          shown={shown}
          polled={q.dataUpdatedAt}
          index={viewing}
          drafts={(s) => byGroup.get(movingFor(s)?.id ?? "") ?? []}
          small={(s) => {
            const g = movingFor(s);
            return g !== undefined && editorsOf(g) !== undefined;
          }}
          aside={(s) => {
            const g = movingFor(s);
            return g ? <Details photos={g.photos.length} editors={editorsOf(g, s.photo.id)} {...resultOf(g, s.item)} /> : null;
          }}
          onIndex={(i) => {
            setViewing(i);
            const g = groups[shown[i].item - 1];
            if (g) setPicked(g.id);
          }}
          onClose={() => {
            if ([...guards.current.values()].map((check) => check()).some(Boolean)) return; // a quantity still needs fixing
            setViewing(null);
          }}
          onRemove={(s) => void remove(s.photo)}
          onRetake={retake}
          onMove={(s) => {
            const group = movingFor(s);
            setViewing(null);
            if (group) setMoving({ group });
          }}
        />
      )}
      <div className="bottom-bars" ref={barsRef}>
        {selecting && (
          <MergeBar
            picks={chosen.flatMap((id) => {
              const d = groups.filter((g) => g.id === id).map(mergeable)[0];
              return d ? [d] : [];
            })}
            onMerge={() => merge(chosen.flatMap((id) => groups.filter((g) => g.id === id).map(mergeable)[0] ?? []))}
            onDone={endSelecting}
          />
        )}
        <SureBar drafts={onSheet} onApprove={approveSure} onReview={selecting || !toReview ? undefined : review} />
        <SaveBar drafts={all} onSave={saveAll} />
      </div>
      {deleting && (
        <Dialog title="Delete this shoot?" onClose={() => !deleting.busy && setDeleting(null)}>
          {notSaved + unread.length > 0 && <p>{notSaved + unread.length} not saved to Homebox.</p>}
          {savedCount > 0 && <p>Saved items stay in Homebox.</p>}
          {deleting.problem && <p className="field-error" role="alert">{deleting.problem}</p>}
          <div className="outbox-actions">
            <Button variant="danger" busy={deleting.busy} onClick={() => void deleteShoot()}>Delete</Button>
            <Button onClick={() => setDeleting(null)}>Keep</Button>
          </div>
        </Dialog>
      )}
      {hand && <HandFill n={hand.n} onSave={(name, quantity) => saveByHand(hand.group, name, quantity)} onClose={closeHand} />}
      {moving && <PlacePicker collectionId={session.collection.id} value={moving.group.place_id} onPick={(p) => void move(p)} onClose={() => setMoving(null)} />}
    </div>
  );
}
