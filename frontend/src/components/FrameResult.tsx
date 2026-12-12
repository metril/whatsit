import type { ReactNode } from "react";
import type { Draft, GroupAi, Photo } from "../api/types.ts";
import { CHECK_TEXT, marksOf, STATE_ORDER, STATE_TEXT } from "../lib/aiText.ts";
import { Button } from "./Button.tsx";
import { Grease } from "./Film.tsx";
import { Picture } from "./Frame.tsx";

export interface ResultProps {
  /** What the service says about the item; none until the first answer. */
  ai: GroupAi | undefined;
  drafts: Draft[];
  /** AI is set up, so reading can be asked for. */
  canRead: boolean;
  onRead: () => void;
  onHand: () => void;
}

export function Marks({ drafts }: { drafts: Draft[] }) {
  const marks = marksOf(drafts);
  if (marks.length === 0) return null;
  return (
    <ul className="marks" aria-label="Checks">
      {marks.map((c) => (
        <li key={c}>
          <Grease>{CHECK_TEXT[c]}</Grease>
        </li>
      ))}
    </ul>
  );
}

/** Where each item stands once a person has dealt with it: approved, saving, saved (with the way to Homebox), skipped, or what went wrong. */
export function StateMarks({ drafts }: { drafts: Draft[] }) {
  const states = STATE_ORDER.filter((st) => drafts.some((d) => d.state === st));
  if (states.length === 0) return null;
  const saved = drafts.find((d) => d.state === "saved" && d.homebox_url);
  const failed = drafts.find((d) => d.state === "save_failed" && d.problem);
  return (
    <div className="state-marks">
      <ul className="marks" aria-label="Where it stands">
        {states.map((st) => (
          <li key={st} data-state={st}>
            <Grease>{STATE_TEXT[st]}</Grease>
          </li>
        ))}
      </ul>
      {failed && <p className="state-problem">{failed.problem}</p>}
      {saved && (
        <a href={saved.homebox_url!} target="_blank" rel="noopener noreferrer">
          Open in Homebox
        </a>
      )}
    </div>
  );
}

/** The first item's name, how many, its size, and "+2 more". All of it is text, never markup. */
function Summary({ drafts }: { drafts: Draft[] }) {
  const [first, ...rest] = drafts;
  return (
    <>
      <p className="fr-name">
        <span>{first.name}</span>
        {first.quantity > 1 && <span className="fr-qty"> × {first.quantity}</span>}
      </p>
      {first.size && <p className="fr-size">{first.size}</p>}
      {rest.length > 0 && <p className="fr-more">+{rest.length} more</p>}
      <Marks drafts={drafts} />
      <StateMarks drafts={drafts} />
    </>
  );
}

/** What is said, and what can be done, when there are no (current) names to show. */
function Status({ ai, drafts, canRead, onRead, onHand }: ResultProps & { ai: GroupAi }) {
  const both = (text: string) => (
    <>
      <p>{text}</p>
      <div className="fr-actions">
        {canRead && <Button onClick={onRead}>Try again</Button>}
        <Button onClick={onHand}>Fill in by hand</Button>
      </div>
    </>
  );
  switch (ai.state) {
    case "waiting":
      return <p className={ai.stale ? "reading" : ""}>{ai.stale ? "Reading the new photo…" : "Waiting"}</p>;
    case "reading":
      return <p className="reading">{ai.stale ? "Reading the new photo…" : "Reading…"}</p>;
    case "paused":
      return <p>Not read yet</p>;
    case "unread":
      return (
        <>
          <p>Not read yet</p>
          {canRead && (
            <div className="fr-actions">
              <Button onClick={onRead}>Read</Button>
            </div>
          )}
        </>
      );
    case "failed":
      return both(ai.message ?? "This couldn't be read.");
    case "done":
      return drafts.length === 0 ? both("Nothing found") : null;
  }
}

/** Under a frame on the contact sheet. */
export function FrameResult({ id, ...p }: ResultProps & { id?: string }) {
  const { ai, drafts } = p;
  if (!ai) return null;
  const old = ai.stale && drafts.length > 0;
  const skipped = drafts.length > 0 && drafts.every((d) => d.state === "skipped"); // put aside: dimmed, not hidden
  return (
    <div className="frame-result" id={id} data-state={ai.state}>
      {drafts.length > 0 && (
        <div data-stale={old || undefined} data-skipped={skipped || undefined} className={old || skipped ? "dim" : "fade-in"}>
          <Summary drafts={drafts} />
        </div>
      )}
      <Status {...p} ai={ai} />
    </div>
  );
}

const FIELDS: [keyof Draft, string][] = [
  ["description", "Description"],
  ["manufacturer", "Maker"],
  ["model_number", "Model number"],
  ["serial_number", "Serial number"],
  ["size", "Size"],
  ["notes", "Notes"],
];

/** Every item found, with the details that could be read. What could not be read is left out. */
function Items({ drafts, dim }: { drafts: Draft[]; dim: boolean }) {
  return (
    <ol className={`items${dim ? " dim" : ""}`} data-stale={dim || undefined} aria-label="Items found">
      {drafts.map((d) => {
        const rows = FIELDS.filter(([k]) => d[k] !== "").map(([k, label]) => [label, String(d[k])] as const);
        if (d.tags.length > 0) rows.push(["Tags", d.tags.map((t) => t.name).join(", ")]);
        return (
          <li key={d.id}>
            <h3 className="fr-name">
              <span>{d.name}</span>
              {d.quantity > 1 && <span className="fr-qty"> × {d.quantity}</span>}
            </h3>
            <Marks drafts={[d]} />
            {rows.length > 0 && (
              <dl>
                {rows.map(([label, value]) => (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** The selected item: all that was found, how many photos were read, and Read again. */
export function Details({ photos, editors, ...p }: ResultProps & { photos: number; editors?: ReactNode }) {
  const { ai, drafts, canRead, onRead } = p;
  if (!ai) return null;
  const status = drafts.length === 0 || ai.state !== "done";
  return (
    <div className="detail" data-state={ai.state}>
      {drafts.length > 0 && (editors ?? <Items drafts={drafts} dim={ai.stale} />)}
      {status && <Status {...p} ai={ai} />}
      {ai.photos_read > 0 && ai.photos_read < photos && <p className="muted">AI read {ai.photos_read} of {photos} photos</p>}
      {canRead && ai.state === "done" && drafts.some((d) => d.by === "ai") && (
        <div className="fr-actions">
          <Button onClick={onRead}>Read again</Button>
        </div>
      )}
    </div>
  );
}

/** A picture, with a red pencil box round each thing found in it. The boxes are drawing only: the name is on the item. */
export function BoxedPicture({ photo, drafts, ...picture }: { photo: Photo; drafts: Draft[]; size: "thumb" | "view"; alt: string; polled?: number }) {
  const boxes = photo.state === "ready" ? drafts.filter((d) => d.photo_id === photo.id && d.box) : [];
  if (boxes.length === 0) return <Picture photo={photo} {...picture} />;
  const ratio = photo.width && photo.height ? photo.width / photo.height : 4 / 3;
  return (
    <div className="boxed" style={{ "--ratio": ratio } as React.CSSProperties}>
      <Picture photo={photo} {...picture} />
      <svg className="boxes" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true" focusable="false">
        {boxes.map((d) => {
          const [l, t, w, h] = d.box!;
          const r = l + w;
          const b = t + h;
          // A little off square, like a pencil: the line overshoots where it started.
          return <path key={d.id} d={`M${l - 0.006} ${t + 0.004} L${r} ${t - 0.004} L${r + 0.004} ${b} L${l - 0.004} ${b + 0.006} L${l + 0.002} ${t - 0.01}`} />;
        })}
      </svg>
    </div>
  );
}
