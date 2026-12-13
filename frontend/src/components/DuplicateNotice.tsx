import type { Duplicate } from "../api/types.ts";
import { Button } from "./Button.tsx";

const WHY: Record<Duplicate["why"], string> = { serial: "same serial", model: "same model", name: "similar name" };
/** Only a web link is ever followed. */
const safe = (url: string | null) => (url && /^https?:\/\//i.test(url) ? url : null);

/**
 * Above Approve: why the server thinks this is already known. Names are Homebox's or another draft's,
 * so they are shown as text only.
 */
export function DuplicateNotice({
  duplicates,
  onDifferent,
  onAddPhotos,
  busy,
}: {
  duplicates: Duplicate[];
  onDifferent: () => void;
  onAddPhotos: (match: Duplicate) => void;
  busy?: boolean;
}) {
  if (duplicates.length === 0) return null;
  return (
    <section className="dup-notice" aria-label="Possible duplicate">
      <ul>
        {duplicates.map((d) => {
          const link = safe(d.url);
          return (
            <li key={`${d.kind}:${d.id}`}>
              {d.kind === "draft" ? (
                <p>
                  Also on this sheet: <strong>{d.name}</strong>
                </p>
              ) : (
                <>
                  <p>
                    Might already be in Homebox: <strong>{d.name}</strong> ({WHY[d.why]})
                  </p>
                  <div className="row">
                    <Button data-opener="notice" busy={busy} onClick={() => onAddPhotos(d)}>Add photos to it</Button>
                    {link && (
                      <a className="btn" href={link} target="_blank" rel="noopener noreferrer">
                        Open in Homebox
                      </a>
                    )}
                  </div>
                </>
              )}
            </li>
          );
        })}
      </ul>
      <div className="row">
        <Button busy={busy} onClick={onDifferent}>It's different</Button>
      </div>
    </section>
  );
}
