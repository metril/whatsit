import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { useAiStatus, useCollections } from "../api/query.ts";
import type { Found } from "../api/types.ts";
import { chooseCamera, chosenCamera } from "../capture/camera.ts";
import type { Camera } from "../capture/camera.ts";
import { useCamera } from "../capture/useCamera.ts";
import { Button } from "../components/Button.tsx";
import { Film } from "../components/Film.tsx";
import { FoundList } from "../components/FoundList.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { WhatsSent } from "../components/WhatsSent.tsx";
import { NEEDS_A_PERSON } from "../lib/aiText.ts";

const KEY = "whatsit.findCollection";
/** Pauses that last until a person fixes them. Others get one try, and a failure is said in words. */
const LASTING = new Set(["ai_off", "limit", "no_price", "bad_key", "unsupported"]);

const readKept = () => {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
};

function useOnline() {
  return useSyncExternalStore(
    (notify) => {
      window.addEventListener("online", notify);
      window.addEventListener("offline", notify);
      return () => {
        window.removeEventListener("online", notify);
        window.removeEventListener("offline", notify);
      };
    },
    () => navigator.onLine,
  );
}

type Phase = { is: "idle" } | { is: "finding" } | { is: "done"; found: Found; where: string } | { is: "failed"; message: string };

export function Find({ admin = false }: { admin?: boolean }) {
  const collections = useCollections();
  const status = useAiStatus();
  const online = useOnline();
  const list = collections.data?.collections;
  const [kept, setKept] = useState(readKept);
  const chosen = list ? (list.find((c) => c.id === kept) ?? (list.length === 1 ? list[0] : null)) : null;

  const [blob, setBlob] = useState<Blob | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>({ is: "idle" });
  const [said, setSaid] = useState("");
  const ctl = useRef<AbortController | null>(null);
  const pick = useRef<HTMLInputElement>(null);
  const cancelBtn = useRef<HTMLButtonElement>(null);
  const shutterBtn = useRef<HTMLButtonElement>(null);
  const answerHead = useRef<HTMLHeadingElement>(null);
  const failHead = useRef<HTMLHeadingElement>(null);
  const refocus = useRef(false);
  const phoneCam = useRef<HTMLInputElement>(null);

  const [pref, setPref] = useState<Camera>(chosenCamera);
  const [fell, setFell] = useState(false);
  const live = pref === "live" && !fell;
  const cam = useCamera(live && !blob);
  if ((cam.state === "denied" || cam.state === "missing") && !fell) setFell(true);

  // Leaving the page cancels the request and frees the photo; nothing of it is kept.
  const urlRef = useRef<string | null>(null);
  urlRef.current = url;
  useEffect(
    () => () => {
      ctl.current?.abort();
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    },
    [],
  );

  const pause = status.data?.paused ?? null;
  const held = !!pause && LASTING.has(pause.reason);
  const off = held || !online || !chosen;
  const finding = phase.is === "finding";

  async function look(b: Blob, cid: string, name: string) {
    ctl.current?.abort();
    const mine = new AbortController();
    ctl.current = mine;
    setPhase({ is: "finding" });
    try {
      const found = await api.find(cid, b, mine.signal);
      if (!mine.signal.aborted) setPhase({ is: "done", found, where: name });
    } catch (e) {
      if (mine.signal.aborted) return;
      setPhase({ is: "failed", message: e instanceof Error ? e.message : "That didn't work. Try again." });
      if (e instanceof ApiError && e.code === "ai_paused") void status.refetch();
    }
  }
  function take(b: Blob) {
    if (off || !chosen) return;
    if (url) URL.revokeObjectURL(url);
    setBlob(b);
    setUrl(URL.createObjectURL(b));
    void look(b, chosen.id, chosen.name);
  }
  function clear() {
    refocus.current = true;
    ctl.current?.abort();
    if (url) URL.revokeObjectURL(url);
    setBlob(null);
    setUrl(null);
    setPhase({ is: "idle" });
    setSaid("");
  }
  // Focus never falls to the page body: it follows the step that just replaced the button pressed.
  useEffect(() => {
    // After the file picker has handed focus back, so it isn't taken from here again.
    const t = setTimeout(() => {
      if (phase.is === "finding") cancelBtn.current?.focus();
      else if (phase.is === "done") answerHead.current?.focus();
      else if (phase.is === "failed") failHead.current?.focus();
      else if (refocus.current) {
        refocus.current = false;
        shutterBtn.current?.focus();
      }
    }, 0);
    return () => clearTimeout(t);
  }, [phase]);
  async function shutter() {
    if (off) return;
    setSaid("");
    if (!live) return phoneCam.current?.click();
    try {
      take(await cam.takeStill());
    } catch {
      setSaid("The camera isn't ready.");
    }
  }
  function choose(id: string) {
    setKept(id);
    try {
      localStorage.setItem(KEY, id);
    } catch {
      /* storage refused: the choice lasts until the page closes */
    }
  }
  function switchCamera() {
    const next: Camera = live ? "phone" : "live";
    chooseCamera(next);
    setPref(next);
    setFell(false);
  }
  const onFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) take(f);
  };

  const photoShown = blob && url;
  return (
    <div className="page find">
      <div className="page-head">
        <h1>Find</h1>
        <p className="lede">Take or pick a photo of something you own. whatsit shows where it&apos;s kept in Homebox.</p>
      </div>

      {collections.isError && <Problem error={collections.error} onRetry={() => void collections.refetch()} />}
      {list?.length === 0 && <Notice tone="error">There is no collection in Homebox yet. Make one there first.</Notice>}
      {!list && !collections.isError && <p className="state" role="status">Loading your collections.</p>}

      {list && list.length > 1 && (
        <div className="field find-collection">
          <label htmlFor="find-collection">Collection</label>
          <select id="find-collection" value={chosen?.id ?? ""} disabled={!!blob} onChange={(e) => choose(e.target.value)}>
            {!chosen && <option value="">Choose a collection</option>}
            {list.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </div>
      )}

      {pause && held && (
        <div className="ai-pause">
          <Notice>{pause.message}</Notice>
          {NEEDS_A_PERSON.has(pause.reason) && (admin ? <Link to="/settings">Open Settings</Link> : <p className="muted">Ask whoever runs whatsit.</p>)}
        </div>
      )}
      {!online && <Notice>Find needs a connection.</Notice>}

      <Film small frame="Find" label={chosen?.name}>
        <div className="find-stage">
          {photoShown ? (
            <img className="find-photo" src={url} alt="The photo you chose" />
          ) : live ? (
            <>
              <video ref={cam.videoRef} className="find-video" playsInline muted autoPlay aria-label="Camera" />
              {cam.state === "starting" && <p className="find-over" role="status">Starting the camera…</p>}
              {cam.state === "stopped" && <button type="button" className="find-over find-restart" onClick={cam.restart}>Tap to restart the camera</button>}
            </>
          ) : (
            <p className="find-prompt">No photo yet.</p>
          )}
        </div>

        {finding && (
          <div className="find-row">
            <p className="state" role="status">Looking…</p>
            <Button ref={cancelBtn} onClick={clear}>Cancel</Button>
          </div>
        )}
        {phase.is === "failed" && (
          <div className="find-row">
            <h2 ref={failHead} tabIndex={-1}>Find didn&apos;t work</h2>
            <Notice tone="error">{phase.message}</Notice>
            <div className="row">
              <Button variant="primary" unavailable={off} onClick={() => blob && chosen && void look(blob, chosen.id, chosen.name)}>Try again</Button>
              <Button onClick={clear}>Find another</Button>
            </div>
          </div>
        )}
        {phase.is === "done" && <Button onClick={clear}>Find another</Button>}

        {!photoShown && (
          <div className="find-row">
            <div className="row">
              <Button ref={shutterBtn} variant="primary" unavailable={off} onClick={() => void shutter()}>Take photo</Button>
              <Button unavailable={off} onClick={() => pick.current?.click()}>Pick a photo</Button>
              <WhatsSent />
            </div>
            <Button variant="quiet" onClick={switchCamera}>{live ? "Use the phone's camera" : "Show camera here"}</Button>
            <p role="status" className="field-error">{said}</p>
            {fell && <p className="muted">{cam.state === "denied" ? "This browser wasn't allowed to use the camera, so the phone's camera opens instead." : "No camera could be found here, so the phone's camera opens instead."}</p>}
          </div>
        )}
      </Film>

      {phase.is === "done" && (
        <section className="find-answer" aria-label="Result">
          <h2 ref={answerHead} tabIndex={-1}>{phase.found.state === "found" && phase.found.results.length > 0 ? "Where it is" : phase.found.state === "nothing" ? "Couldn't tell" : "Not found"}</h2>
          {phase.found.state === "found" && phase.found.results.length > 0 && <FoundList results={phase.found.results} />}
          {(phase.found.state === "not_found" || (phase.found.state === "found" && phase.found.results.length === 0)) && (
            <>
              <Notice>Not found in {phase.where}. It may not be catalogued yet.</Notice>
              <p className="muted">Looked for: {phase.found.looked_for}</p>
            </>
          )}
          {phase.found.state === "nothing" && <Notice>Couldn&apos;t tell what this is. Try a closer photo.</Notice>}
        </section>
      )}

      <input ref={phoneCam} type="file" accept="image/*" capture="environment" className="sr-only" tabIndex={-1} aria-hidden="true" data-testid="find-camera" onChange={onFile} />
      <input ref={pick} type="file" accept="image/*" className="sr-only" tabIndex={-1} aria-hidden="true" data-testid="find-pick" onChange={onFile} />
    </div>
  );
}
