import { useCallback, useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { drawStill } from "./still.ts";

export type CameraState = "starting" | "live" | "stopped" | "denied" | "missing";

type Result = { run: number; state: CameraState };

function why(e: unknown): CameraState {
  const name = (e as { name?: string } | null)?.name;
  if (name === "NotAllowedError" || name === "SecurityError") return "denied";
  if (name === "NotFoundError" || name === "OverconstrainedError" || name === "DevicesNotFoundError") return "missing";
  return "stopped"; // in use by another app, a hardware fault: worth a tap to try again
}

/** The rear camera on screen while `on` and the page is visible. Never leaves the camera running behind the person's back. */
export function useCamera(on: boolean): {
  videoRef: RefObject<HTMLVideoElement | null>;
  state: CameraState;
  restart: () => void;
  takeStill: () => Promise<Blob>;
} {
  const videoRef = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const [run, setRun] = useState(0);
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  const [result, setResult] = useState<Result>({ run: -1, state: "starting" });

  useEffect(() => {
    const onVisible = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);

  useEffect(() => {
    if (!on || !visible) return;
    let dead = false;
    let mine: MediaStream | null = null;
    let waiting = () => {};
    const video = videoRef.current; // the same element for the whole run
    void (async () => {
      let got: MediaStream;
      try {
        if (!navigator.mediaDevices?.getUserMedia) throw Object.assign(new Error("no camera"), { name: "NotFoundError" });
        got = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" }, width: { ideal: 4032 }, height: { ideal: 3024 } },
          audio: false,
        });
      } catch (e) {
        if (!dead) setResult({ run, state: why(e) });
        return;
      }
      if (dead) {
        got.getTracks().forEach((t) => t.stop());
        return;
      }
      mine = got;
      stream.current = got;
      const stopped = () => !dead && setResult({ run, state: "stopped" }); // a call, another app, the phone locking
      for (const t of got.getTracks()) {
        t.addEventListener("ended", stopped);
        t.addEventListener("mute", stopped);
      }
      if (video) {
        video.srcObject = got;
        void Promise.resolve(video.play?.()).catch(() => {}); // autoplay refused: the first tap starts it
      }
      // Live only once the screen has a picture: before that the shutter would find nothing to take.
      const live = () => !dead && setResult({ run, state: "live" });
      if (!video || video.readyState >= 2) live();
      else {
        video.addEventListener("loadeddata", live, { once: true });
        waiting = () => video.removeEventListener("loadeddata", live);
      }
    })();
    return () => {
      dead = true;
      waiting();
      mine?.getTracks().forEach((t) => t.stop());
      if (stream.current === mine) stream.current = null;
      if (video && video.srcObject === mine) video.srcObject = null;
    };
  }, [on, visible, run]);

  const restart = useCallback(() => setRun((r) => r + 1), []);

  const takeStill = useCallback(async (): Promise<Blob> => {
    const video = videoRef.current;
    const track = stream.current?.getVideoTracks()[0];
    if (!video || !track || track.readyState !== "live" || track.muted || video.readyState < 2) {
      throw new Error("The camera isn't ready.");
    }
    return drawStill(video);
  }, []);

  const state: CameraState = !on || !visible ? "stopped" : result.run === run ? result.state : "starting";
  return { videoRef, state, restart, takeStill };
}
