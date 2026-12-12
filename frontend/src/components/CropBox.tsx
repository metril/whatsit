import { useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent, PointerEvent } from "react";
import type { Box, Photo } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Picture } from "./Frame.tsx";

const MIN = 0.02; // the smallest side the server takes
const STEP = 0.01;
const WHOLE: Box = [0, 0, 1, 1];
const r4 = (v: number) => Math.round(v * 1e4) / 1e4;
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

type Grab = "move" | "nw" | "ne" | "sw" | "se";
const CORNERS: Grab[] = ["nw", "ne", "sw", "se"];

/** One corner or the whole box moved by (dx, dy), each a part of the photo. Always inside the photo and never under MIN. */
function dragged(from: Box, grab: Grab, dx: number, dy: number): Box {
  const [l, t, w, h] = from;
  if (grab === "move") return [r4(clamp(l + dx, 0, 1 - w)), r4(clamp(t + dy, 0, 1 - h)), w, h];
  const west = grab.endsWith("w");
  const north = grab.startsWith("n");
  const left = west ? clamp(l + dx, 0, l + w - MIN) : l;
  const right = west ? l + w : clamp(l + w + dx, l + MIN, 1);
  const top = north ? clamp(t + dy, 0, t + h - MIN) : t;
  const bottom = north ? t + h : clamp(t + h + dy, t + MIN, 1);
  return [r4(left), r4(top), r4(right - left), r4(bottom - top)];
}

/** The AI's crop (or a person's) on the photo it is cut from. Drag the box or a corner; the arrow keys move it, Shift and the arrow keys resize it. */
export function CropBox({
  photos,
  photoId,
  crop,
  onChange,
  onUsePhoto,
  polled,
  readOnly,
  followId,
}: {
  photos: Photo[];
  /** The photo the item is cut from; null while the item has none. */
  photoId: string | null;
  /** null is the whole photo (or the automatic crop, which the server works out). */
  crop: Box | null;
  /** A null crop goes back to automatic. */
  onChange: (crop: Box | null) => void;
  onUsePhoto: (photoId: string) => void;
  polled?: number;
  readOnly?: boolean;
  /** Something else (the photo viewer) chooses which photo is shown: this follows it and has no arrows of its own. */
  followId?: string;
}) {
  const [at, setAt] = useState(() => Math.max(0, photos.findIndex((p) => p.id === photoId)));
  const followAt = followId === undefined ? -1 : photos.findIndex((p) => p.id === followId);
  if (followAt >= 0 && followAt !== at) setAt(followAt);
  const stage = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<{ grab: Grab; x: number; y: number; from: Box; live: Box } | null>(null);
  const shown = photos[Math.min(at, photos.length - 1)];
  if (followId !== undefined && followAt < 0) return <p className="muted crop-wait">This photo is still being made. Its crop is here when it is ready.</p>;
  if (!shown) return null;
  const own = shown.id === photoId;
  const ready = shown.state === "ready" && !shown.purged;
  const box = drag?.live ?? crop ?? WHOLE;
  const ratio = shown.width && shown.height ? shown.width / shown.height : 4 / 3;
  const off = readOnly === true;

  function key(e: KeyboardEvent) {
    if (off || e.target !== e.currentTarget) return;
    const by: Record<string, [number, number]> = { ArrowLeft: [-STEP, 0], ArrowRight: [STEP, 0], ArrowUp: [0, -STEP], ArrowDown: [0, STEP] };
    const d = by[e.key];
    if (!d) return;
    e.preventDefault();
    e.stopPropagation();
    const [l, t, w, h] = box;
    if (e.shiftKey) onChange([l, t, r4(clamp(w + d[0], MIN, 1 - l)), r4(clamp(h + d[1], MIN, 1 - t))]);
    else onChange([r4(clamp(l + d[0], 0, 1 - w)), r4(clamp(t + d[1], 0, 1 - h)), w, h]);
  }
  const down = (grab: Grab) => (e: PointerEvent) => {
    if (off) return;
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    setDrag({ grab, x: e.clientX, y: e.clientY, from: box, live: box });
  };
  const move = (e: PointerEvent) => {
    if (!drag) return;
    const rect = stage.current?.getBoundingClientRect();
    if (!rect || rect.width === 0 || rect.height === 0) return;
    setDrag({ ...drag, live: dragged(drag.from, drag.grab, (e.clientX - drag.x) / rect.width, (e.clientY - drag.y) / rect.height) });
  };
  const up = (e: PointerEvent) => {
    if (!drag) return;
    const rect = stage.current?.getBoundingClientRect();
    const live = rect && rect.width > 0 && rect.height > 0 ? dragged(drag.from, drag.grab, (e.clientX - drag.x) / rect.width, (e.clientY - drag.y) / rect.height) : drag.live;
    setDrag(null);
    if (live.some((v, i) => v !== drag.from[i])) onChange(live);
  };

  const [l, t, w, h] = box;
  const place = (b: Box): CSSProperties => ({ left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${b[2] * 100}%`, height: `${b[3] * 100}%` });
  return (
    <div className="crop">
      <div className="film">
        <div className="film-body crop-picture">
          <div className="crop-stage" ref={stage} style={{ "--ratio": ratio } as CSSProperties}>
            <Picture photo={shown} size="view" polled={polled} alt={`Photo ${at + 1} of ${photos.length}`} />
            {own && ready && (
              <>
                <svg className="crop-frame" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true" focusable="false">
                  <path className="crop-dim" fillRule="evenodd" d={`M0 0H1V1H0Z M${l} ${t}V${t + h}H${l + w}V${t}Z`} />
                  <path className="crop-line" d={`M${l - 0.004} ${t + 0.003} L${l + w} ${t - 0.003} L${l + w + 0.003} ${t + h} L${l - 0.003} ${t + h + 0.004} L${l + 0.002} ${t - 0.008}`} />
                </svg>
                <div
                  className="crop-area"
                  role="group"
                  tabIndex={off ? -1 : 0}
                  aria-label="Crop. Arrow keys move the box. Shift and arrow keys make it bigger or smaller."
                  onKeyDown={key}
                >
                  <div className="crop-box" data-grab="move" style={place(box)} onPointerDown={down("move")} onPointerMove={move} onPointerUp={up} onPointerCancel={() => setDrag(null)}>
                    {CORNERS.map((c) => (
                      <span key={c} className="crop-handle" data-grab={c} onPointerDown={down(c)} onPointerMove={move} onPointerUp={up} onPointerCancel={() => setDrag(null)} />
                    ))}
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      </div>
      <div className="crop-buttons">
        {photos.length > 1 && followId === undefined && (
          <>
            <Button onClick={() => setAt((i) => Math.max(0, i - 1))} unavailable={at === 0} aria-label="Previous photo">←</Button>
            <Button onClick={() => setAt((i) => Math.min(photos.length - 1, i + 1))} unavailable={at === photos.length - 1} aria-label="Next photo">→</Button>
          </>
        )}
        {!own && ready && !off && <Button onClick={() => onUsePhoto(shown.id)}>Use this photo</Button>}
        {own && ready && !off && (
          <>
            <Button onClick={() => onChange([...WHOLE])}>Whole photo</Button>
            <Button onClick={() => onChange(null)}>Back to automatic</Button>
          </>
        )}
      </div>
    </div>
  );
}
