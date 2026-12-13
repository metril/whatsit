import type { FoundItem } from "../api/types.ts";
import { showPath } from "../lib/places.ts";

/** What Find thinks it is: where it's kept first, since that is what was asked. All text here is plain text. */
export function FoundList({ results }: { results: FoundItem[] }) {
  return (
    <ul className="found-list" aria-label="Matches">
      {results.map((r) => (
        <li key={r.id} className="found-card">
          <p className="found-path">{r.place.length > 0 ? showPath(r.place) : "Place unknown"}</p>
          <p className="found-name">
            <strong>{r.name}</strong>
            <span className="found-chip" data-likely={r.likely || undefined}>{r.likely ? "Likely" : "Maybe"}</span>
          </p>
          {r.reason && <p className="muted found-reason">{r.reason}</p>}
          {r.url && (
            <a className="btn" href={r.url} target="_blank" rel="noreferrer">
              Open in Homebox<span className="sr-only"> ({r.name}, opens in a new tab)</span>
            </a>
          )}
        </li>
      ))}
    </ul>
  );
}
