import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent } from "react";
import { Navigate, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError, loginUrl } from "../api/client.ts";
import { useDrafts } from "../api/query.ts";
import type { Scan } from "../api/types.ts";
import { chooseCamera, chosenCamera } from "../capture/camera.ts";
import type { Camera } from "../capture/camera.ts";
import { newId, outbox } from "../capture/outbox.ts";
import type { Kept, Shot } from "../capture/outbox.ts";
import { person } from "../capture/person.ts";
import { clearOpened, loadPrefs, markOpened, nextSeq, photoLost, refuse, savePrefs } from "../capture/shoot.ts";
import { uploader } from "../capture/uploader.ts";
import { useCamera } from "../capture/useCamera.ts";
import { useOutbox } from "../capture/useOutbox.ts";
import { Button } from "../components/Button.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Notice } from "../components/Notice.tsx";
import { PlacePicker } from "../components/PlacePicker.tsx";
import type { PickedPlace } from "../components/PlacePicker.tsx";
import { ScanButton } from "../components/ScanButton.tsx";
import { Tray } from "../components/Tray.tsx";
import type { Frame, Safety } from "../components/Tray.tsx";
import { pathOf, showPath } from "../lib/places.ts";

export interface ShootWho {
  id: number;
  name: string;
  /** Whether the server has been asked and said so: signed in, signed out, or not heard yet (no signal, or still loading). */
  sign: "in" | "out" | "unknown";
}

const KEEP_FRAMES = 30; // the tray shows the latest; every photo is still kept

/** The group a photo goes into: one item, one or more photos. */
interface Group {
  id: string;
  item: number;
  n: number;
}
interface Held {
  key: string;
  shot: Shot;
  blob: Blob;
}

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** /shoot makes the session's id on the phone and moves to it, so shooting never waits for the server. */
export function Shoot({ who }: { who: ShootWho }) {
  const { sessionId } = useParams();
  const [fresh] = useState(newId);
  // The person the screen started with stays until nothing is only in memory: a late answer naming someone else must not drop photos.
  const [exposed, setExposed] = useState(false);
  const used = useRef(who);
  if (!exposed) used.current = who;
  if (!sessionId) return <Navigate to={`/shoot/${fresh}`} replace />;
  return <Session key={`${used.current.id}:${sessionId}`} who={used.current} sessionId={sessionId} onExposed={setExposed} />;
}

function Session({ who, sessionId, onExposed }: { who: ShootWho; sessionId: string; onExposed: (on: boolean) => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const { count: waiting, blocked } = useOutbox(who.id);

  useEffect(() => {
    if (who.sign === "in") person.remember({ id: who.id, name: who.name });
    return uploader.start(who.id, { onPersonChanged: () => void client.resetQueries({ queryKey: ["me"] }) });
  }, [who.id, who.name, who.sign, client]);

  // Which camera
  const [pref, setPref] = useState<Camera>(chosenCamera);
  const [fell, setFell] = useState<null | "denied" | "missing">(null);
  const live = pref === "live" && !fell;
  const cam = useCamera(live);
  if ((cam.state === "denied" || cam.state === "missing") && fell !== cam.state) setFell(cam.state);
  function switchCamera() {
    const next: Camera = live ? "phone" : "live";
    chooseCamera(next);
    setPref(next);
    setFell(null);
  }

  // Collection and place
  const [prefs, setPrefs] = useState(() => loadPrefs(who.id));
  const collections = useQuery({ queryKey: ["collections"], queryFn: api.collections, enabled: who.sign === "in" });
  const list = collections.data?.collections;
  const collectionId =
    prefs.collectionId && (!list || list.some((c) => c.id === prefs.collectionId)) ? prefs.collectionId : list?.length === 1 ? list[0].id : null;
  const here = prefs.collectionId === collectionId; // a place belongs to its collection
  const placeId = here ? prefs.placeId : null;
  const placePath = here ? prefs.placePath : [];
  // With one collection and none kept, keep it now: the next start then needs no signal.
  const onlyId = list?.length === 1 ? list[0].id : null;
  useEffect(() => {
    if (onlyId && !prefs.collectionId) remember({ collectionId: onlyId, placeId: null, placePath: [] });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onlyId, prefs.collectionId]);
  const [picking, setPicking] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const exposedRef = useRef(false);
  // One extra history entry while something is only in memory, so Back lands on this screen and asks. Never more than one.
  const guard = useRef(false);
  const leaving = useRef(false); // set once the screen is on its way out
  const popping = useRef<(() => void)[]>([]); // waiting for the guard's pop to finish
  const leave = (then: () => void) => {
    leaving.current = true;
    dropGuard(() => {
      leaving.current = false; // a collection switch stays on the screen
      then();
    });
  };
  /** Takes the guard entry off the history (if there is one), then runs `then`. */
  function dropGuard(then: () => void) {
    if (guard.current) {
      guard.current = false;
      popping.current.push(then);
      window.history.back();
    } else if (popping.current.length > 0) popping.current.push(then);
    else then();
  }
  const [after, setAfter] = useState<null | (() => void)>(null); // what to do once nothing is only in memory
  // A retake arrives as ?group=…&replaces=…: the first photo goes into that item and stands in for the old one.
  const [params] = useSearchParams();
  const retake = useRef<{ groupId: string; replaces: string } | null>(
    params.get("group") && params.get("replaces") ? { groupId: params.get("group")!, replaces: params.get("replaces")! } : null,
  );
  const [retaking, setRetaking] = useState(retake.current !== null);
  const group = useRef<Group | null>(retake.current ? { id: retake.current.groupId, item: 1, n: 0 } : null);
  const [hasGroup, setHasGroup] = useState(retake.current !== null);
  function remember(next: typeof prefs) {
    setPrefs(next);
    savePrefs(who.id, next);
  }
  function pickPlace(p: PickedPlace | null) {
    // Later photos only, and a new item: what is already taken keeps its place.
    group.current = null;
    setHasGroup(false);
    remember({ collectionId, placeId: p?.id ?? null, placePath: p?.path ?? [] });
    setPicking(false);
  }
  async function scanned(scan: Scan) {
    if (!scan.place || collectionId === null) throw new Error(`That's an item label. To add photos to it, choose it under "Add to an item in Homebox" on the sheet.`);
    const tree = await api.places(collectionId).catch(() => []);
    const path = pathOf(tree, scan.place.id);
    pickPlace({ id: scan.place.id, path: path.length > 0 ? path : [scan.place.name] });
  }
  function pickCollection(id: string) {
    if (exposedRef.current) return setAfter(() => () => pickCollection(id)); // photos only in memory: wait, or save them
    // Through leave: a guard entry still being taken off must finish before the address changes.
    leave(() => {
      setChoosing(false);
      savePrefs(who.id, { collectionId: id, placeId: null, placePath: [] });
      navigate(`/shoot/${newId()}`, { replace: true }); // a session is one collection
    });
  }

  // What was taken
  const items = useRef(retake.current ? 1 : 0);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const [frames, setFrames] = useState<Frame[]>([]);
  const [count, setCount] = useState(0);
  // Names found by the AI, shown under the tray. A request of its own: no retries, and nothing here ever waits for it or says it failed.
  const found = useDrafts(sessionId, { enabled: count > 0, lenient: true, quiet: true });
  const named = useMemo(() => {
    const first = new Map<string, string>();
    for (const d of found.data?.drafts ?? []) if (!first.has(d.group_id)) first.set(d.group_id, d.name);
    return frames.map((f) => (f.groupId && first.has(f.groupId) ? { ...f, name: first.get(f.groupId) } : f));
  }, [frames, found.data]);
  const [held, setHeld] = useState<Held[]>([]);
  // Every photo that is only in memory (being rescued, or not rescued): leaving the screen would lose it.
  const [risky, setRisky] = useState<Held[]>([]);
  const [busy, setBusy] = useState(0); // taps whose photo is not yet written
  const safe = (key: string) => setRisky((r) => r.filter((x) => x.key !== key));
  const [notice, setNotice] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [lost] = useState(photoLost); // read once: the mark is cleared right after the screen opens
  const [lostShown, setLostShown] = useState(true);
  useEffect(() => clearOpened(), []);
  const urls = useRef(new Set<string>());
  useEffect(() => {
    const all = urls.current;
    return () => all.forEach((u) => URL.revokeObjectURL(u));
  }, []);

  const setSafety = (key: string, safety: Safety) => setFrames((f) => f.map((x) => (x.key === key ? { ...x, safety } : x)));
  function addFrame(frame: Frame) {
    setFrames((f) => {
      const next = [...f, frame];
      for (const gone of next.splice(0, Math.max(0, next.length - KEEP_FRAMES))) {
        URL.revokeObjectURL(gone.url);
        urls.current.delete(gone.url);
      }
      return next;
    });
  }
  /** Not yet safe stays said until the server has it; if it never can, the shutter is held and the photo is offered back. */
  function settle(kept: Kept, shot: Shot, blob: Blob) {
    if (kept.where !== "nowhere") {
      safe(shot.id);
      return setSafety(shot.id, "kept");
    }
    setSafety(shot.id, "pending");
    setRisky((r) => [...r.filter((x) => x.key !== shot.id), { key: shot.id, shot, blob }]);
    void kept.rescued.then((ok) => {
      if (ok) {
        safe(shot.id);
        return setSafety(shot.id, "kept");
      }
      setSafety(shot.id, "lost");
      setHeld((h) => [...h, { key: shot.id, shot, blob }]);
    });
  }

  const ready = collectionId !== null && held.length === 0;
  const camOk = !live || cam.state === "live";

  async function keepPhoto(blob: Blob, g: Group, takenAt: string, c: { collectionId: string; placeId: string | null; placePath: string[] }) {
    const shot: Shot = {
      id: newId(),
      owner: who.id,
      ownerName: who.name,
      sessionId,
      collectionId: c.collectionId,
      groupId: g.id,
      placeId: c.placeId,
      placePath: c.placePath,
      seq: nextSeq(who.id),
      takenAt,
      type: blob.type || "image/jpeg",
      bytes: await blob.arrayBuffer(),
      state: "waiting",
    };
    if (retake.current && retake.current.groupId === g.id) {
      shot.replaces = retake.current.replaces; // once: later photos of the item are extra ones
      retake.current = null;
      setRetaking(false);
    }
    const url = URL.createObjectURL(blob);
    urls.current.add(url);
    g.n++;
    addFrame({ key: shot.id, url, item: g.item, safety: "saving", groupId: g.id });
    setCount((n) => n + 1);
    if (prefs.collectionId !== c.collectionId) remember({ collectionId: c.collectionId, placeId: c.placeId, placePath: c.placePath });
    const kept = await outbox.keep(shot);
    if (shot.replaces) navigate(pathname, { replace: true }); // used: a reload must not arm it again
    settle(kept, shot, blob);
  }

  /** The item a photo goes into, decided at the tap: a new one, or the one in progress. */
  function itemFor(kind: "new" | "same"): Group | null {
    if (retake.current && group.current) return group.current; // a retake: the shutter and "Same item" both shoot into that item
    if (kind === "same" && group.current) return group.current;
    if (kind === "same") return null;
    group.current = { id: newId(), item: ++items.current, n: 0 };
    setHasGroup(true);
    return group.current;
  }
  const undoEmpty = (g: Group) => {
    if (g.n === 0 && group.current === g) {
      group.current = null;
      items.current--;
      setHasGroup(false);
    }
  };

  /** One at a time, in the order pressed. Counted from the tap, so leaving waits for it. */
  function enqueue(job: () => Promise<void>) {
    setBusy((n) => n + 1);
    queue.current = queue.current.then(job).finally(() => setBusy((n) => n - 1));
  }

  const phoneInput = useRef<HTMLInputElement>(null);
  const libraryInput = useRef<HTMLInputElement>(null);
  const opened = useRef<{ g: Group; c: { collectionId: string; placeId: string | null; placePath: string[] } } | null>(null);

  function press(kind: "new" | "same") {
    if (!ready || !camOk || collectionId === null) return;
    setNotice(null);
    setLostShown(false);
    const g = itemFor(kind);
    if (!g) return;
    const c = { collectionId, placeId, placePath };
    if (!live) {
      markOpened();
      opened.current = { g, c };
      phoneInput.current?.click();
      return;
    }
    // The frame is taken now, at the tap; only writing it waits its turn.
    const at = new Date().toISOString();
    const still = cam.takeStill();
    still.catch(() => {});
    enqueue(async () => {
      try {
        await keepPhoto(await still, g, at, c);
      } catch {
        undoEmpty(g);
        setNotice("That picture didn't save. Take it again.");
      }
    });
  }

  useEffect(() => {
    // A cancelled camera is not a lost photo.
    const input = phoneInput.current;
    const onCancel = () => {
      clearOpened();
      if (opened.current) undoEmpty(opened.current.g);
      opened.current = null;
    };
    input?.addEventListener("cancel", onCancel);
    return () => input?.removeEventListener("cancel", onCancel);
  });

  function onPhonePhoto(e: ChangeEvent<HTMLInputElement>) {
    const files = [...(e.target.files ?? [])];
    e.target.value = "";
    clearOpened();
    const o = opened.current;
    opened.current = null;
    if (!o) return;
    const bad = files.map(refuse).filter((x): x is string => x !== null);
    setProblems(bad);
    enqueue(async () => {
      try {
        for (const f of files) if (!refuse(f)) await keepPhoto(f, o.g, new Date(f.lastModified || Date.now()).toISOString(), o.c);
      } catch {
        setNotice("That picture didn't save. Take it again.");
      }
      undoEmpty(o.g); // nothing usable came back
    });
  }

  function onLibrary(e: ChangeEvent<HTMLInputElement>) {
    const files = [...(e.target.files ?? [])];
    e.target.value = "";
    if (files.length === 0 || collectionId === null) return;
    const bad = files.map(refuse).filter((x): x is string => x !== null);
    setProblems(bad);
    setLostShown(false);
    const c = { collectionId, placeId, placePath };
    enqueue(async () => {
      for (const f of files) {
        if (refuse(f)) continue;
        const g = itemFor("new")!; // each picture is its own item, in the order the phone gives them
        try {
          await keepPhoto(f, g, new Date(f.lastModified || Date.now()).toISOString(), c);
        } catch {
          undoEmpty(g);
          setProblems((p) => [...p, `${f.name} couldn't be read.`]);
        }
      }
    });
  }

  function saveHeld(h: Held) {
    download(h.blob, `photo-${h.shot.takenAt.replace(/[^0-9A-Za-z]/g, "")}.jpg`);
    setHeld((x) => x.filter((y) => y.key !== h.key));
    safe(h.key);
    setSafety(h.key, "saved");
    setNotice("Your phone was asked to save it. Check your downloads.");
  }
  async function tryHeld(h: Held) {
    setHeld((x) => x.filter((y) => y.key !== h.key));
    setSafety(h.key, "pending");
    settle(await outbox.keep(h.shot), h.shot, h.blob);
  }

  const exposed = risky.length + busy > 0;
  exposedRef.current = exposed;
  useEffect(() => onExposed(exposed), [exposed, onExposed]);
  useEffect(() => {
    if (!exposed) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    if (!guard.current && popping.current.length === 0) {
      window.history.pushState(window.history.state, "");
      guard.current = true;
    }
    return () => window.removeEventListener("beforeunload", warn);
  }, [exposed]);
  useEffect(() => {
    if (!exposed) dropGuard(() => {}); // everything is safe: the extra entry goes
  }, [exposed]);
  useEffect(() => {
    const onPop = () => {
      const done = popping.current.splice(0);
      if (done.length > 0) {
        done.forEach((f) => f()); // the guard's own pop
        if (exposedRef.current && !guard.current && !leaving.current) {
          window.history.pushState(window.history.state, ""); // something became unsafe meanwhile
          guard.current = true;
        }
        return;
      }
      if (!guard.current) return; // an ordinary move, not ours
      guard.current = false; // Back took the guard: put it back and ask
      if (exposedRef.current) {
        window.history.pushState(window.history.state, "");
        guard.current = true;
        setAfter(() => () => leave(() => navigate(-1)));
      }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [navigate]);
  useEffect(
    () => () => {
      // The screen ended some other way (a redirect to sign-in, a sign-out): its guard entry goes too.
      if (guard.current) {
        guard.current = false;
        window.history.back();
      }
    },
    [],
  );
  useEffect(() => {
    if (after && !exposed) {
      setAfter(null);
      after();
    }
  }, [after, exposed]);
  function saveAll() {
    for (const h of risky) saveHeld(h);
  }

  const placeText = placeId ? showPath(placePath) : "No place yet";
  const latest = frames.at(-1);
  const needs = blocked === "reconnect" || blocked === "no_access" || blocked === "server_full";
  const off = (v: boolean) => (v ? true : undefined);

  return (
    <main className="shoot">
      <div className="shoot-stage">
        {live ? (
          <video ref={cam.videoRef} className="shoot-video" playsInline muted autoPlay aria-label="Camera" />
        ) : latest ? (
          <img className="shoot-last" src={latest.url} alt="" />
        ) : (
          <p className="shoot-prompt">Tap the shutter to open your phone's camera.</p>
        )}
        {live && cam.state === "starting" && <p className="shoot-over" role="status">Starting the camera…</p>}
        {live && cam.state === "stopped" && (
          <button type="button" className="shoot-over shoot-restart" onClick={cam.restart}>Tap to restart the camera</button>
        )}
      </div>

      <header className="shoot-top">
        <button type="button" className="shoot-place" onClick={() => setPicking(true)} aria-disabled={off(collectionId === null)} aria-haspopup="dialog">
          <span className="shoot-place-label">Place</span>
          <span className="shoot-place-name">{placeText}</span>
        </button>
        <div className="shoot-tools">
          <Button variant="quiet" onClick={switchCamera}>{live ? "Use the phone's camera" : "Show camera here"}</Button>
          {collectionId && <ScanButton collectionId={collectionId} label="Scan bin" variant="quiet" takeStill={live ? cam.takeStill : undefined} onFound={scanned} />}
          <Button variant="quiet" onClick={() => libraryInput.current?.click()} unavailable={!ready}>Add photos</Button>
          {list && list.length > 1 && collectionId && (
            <Button variant="quiet" onClick={() => setChoosing(true)} aria-label="Change collection">
              {list.find((c) => c.id === collectionId)?.name}
            </Button>
          )}
        </div>
      </header>
      <div className="shoot-bottom">
      <div className="shoot-notes">
        {who.sign === "out" && (
          <Notice tone="info">
            You're signed out. Photos stay on this phone and upload after you <a href={loginUrl(pathname + search)}>sign in again</a>.
          </Notice>
        )}
        {fell && (
          <Notice tone="info">
            {fell === "denied"
              ? "This browser wasn't allowed to use the camera, so the phone's camera opens instead. Allow the camera in the browser's settings to see it here."
              : "No camera could be found here, so the phone's camera opens instead."}
          </Notice>
        )}
        {lost && lostShown && <Notice tone="error">That photo didn't arrive. Take it again.</Notice>}
        {collections.isError && !collectionId && (
          <Notice tone="error">
            {collections.error instanceof ApiError && collections.error.status === 0
              ? "There is no signal. Choosing a collection needs signal once; after that, shooting works without it."
              : "Your collections can't be read, so there is nowhere to put photos yet. Connect once to choose."}{" "}
            <button type="button" className="linklike" onClick={() => void collections.refetch()}>Try again</button>
          </Notice>
        )}
        {!collectionId && !list && !collections.isError && (
          <Notice tone="info">
            {who.sign === "in" ? "Loading your collections." : "Choosing a collection needs signal once; after that, shooting works without it. Connect, then choose."}
          </Notice>
        )}
        {list?.length === 0 && <Notice tone="error">There is no collection in Homebox yet. Make one there first.</Notice>}
        {held.length > 0 && (
          <div className="hold" role="alert">
            <p>This phone is out of space. Connect to upload this photo, or save it to your phone.</p>
            <div className="outbox-actions">
              <Button variant="primary" onClick={() => saveHeld(held[0])}>Save to phone</Button>
              <Button onClick={() => void tryHeld(held[0])}>Try again</Button>
            </div>
          </div>
        )}
        {notice && <Notice tone="info">{notice}</Notice>}
        {retaking && <Notice tone="info">Retaking a photo. The old one stays until the new one is saved.</Notice>}
        {problems.map((p) => (
          <Notice key={p} tone="error">{p} It was skipped.</Notice>
        ))}
        {waiting > 0 && (
          <p className="shoot-status" role="status">
            {waiting} {waiting === 1 ? "photo" : "photos"} waiting on this phone
            {blocked === "offline" ? ": no signal" : blocked === "signed_out" ? ": sign in to send them" : ""}.
            {needs && " Press Done to see what needs you."}
          </p>
        )}
      </div>

      <Tray frames={named} />

      <div className="shoot-controls">
        <Button onClick={() => press("same")} unavailable={!ready || !camOk || !hasGroup}>Same item</Button>
        <button
          type="button"
          className="shutter"
          aria-label="Take photo"
          aria-disabled={off(!ready || !camOk)}
          onClick={() => press("new")}
        >
          <span />
        </button>
        <Button onClick={() => (exposed ? setAfter(() => () => leave(() => navigate("/", { replace: true }))) : leave(() => navigate("/", { replace: true })))}>
          Done{count > 0 ? ` (${count})` : ""}
        </Button>
      </div>
      </div>

      <input ref={phoneInput} type="file" accept="image/*" capture="environment" className="sr-only" tabIndex={-1} aria-hidden="true" data-testid="phone-camera" onChange={onPhonePhoto} />
      <input ref={libraryInput} type="file" accept="image/*" multiple className="sr-only" tabIndex={-1} aria-hidden="true" data-testid="library" onChange={onLibrary} />

      {after && exposed && (
        <Dialog
          title={risky.length > 0 ? `${risky.length + busy} ${risky.length + busy === 1 ? "photo isn't" : "photos aren't"} safe yet` : `Saving ${busy} ${busy === 1 ? "photo" : "photos"}`}
          onClose={() => setAfter(null)}
        >
          <p>
            {risky.length > 0
              ? "Leaving loses what is only on the screen unless the server has it or you save it to your phone."
              : "One moment. This goes on by itself when they are saved."}
          </p>
          <div className="outbox-actions">
            {risky.length > 0 && <Button variant="primary" onClick={saveAll}>Save to phone</Button>}
            <Button onClick={() => setAfter(null)}>Wait</Button>
          </div>
        </Dialog>
      )}
      {picking && collectionId && <PlacePicker collectionId={collectionId} value={placeId} onPick={pickPlace} onClose={() => setPicking(false)} />}
      {list && list.length > 1 && (choosing || !collectionId) && (
        <Dialog title="Which collection?" onClose={() => setChoosing(false)}>
          <div className="stack-s">
            {list.map((c) => (
              <Button key={c.id} wide onClick={() => pickCollection(c.id)}>{c.name}</Button>
            ))}
          </div>
        </Dialog>
      )}
    </main>
  );
}
