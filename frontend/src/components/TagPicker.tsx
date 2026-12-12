import type { Tag } from "../api/types.ts";

/** Tags of the collection to tick. A tag the item already has stays in the list even if Homebox no longer lists it. */
export function TagPicker({
  chosen,
  all,
  readOnly,
  onChange,
  newTags = [],
  onRemoveNew,
}: {
  chosen: Tag[];
  all: Tag[] | undefined;
  readOnly?: boolean;
  onChange: (ids: string[]) => void;
  /** Names that will be made in Homebox when this is saved. */
  newTags?: string[];
  onRemoveNew?: (name: string) => void;
}) {
  const list = [...(all ?? [])];
  for (const t of chosen) if (!list.some((x) => x.id === t.id)) list.push(t);
  const on = new Set(chosen.map((t) => t.id));
  return (
    <fieldset className="tag-picker">
      <legend>Tags</legend>
      {list.length === 0 && <p className="muted">{all === undefined ? "Loading tags…" : "This collection has no tags."}</p>}
      {newTags.length > 0 && (
        <ul className="new-tags" aria-label="New tags">
          {newTags.map((n) => (
            <li key={n} className="new-tag">
              <span>{n}</span>
              <span className="new-flag">new</span>
              {!readOnly && (
                <button type="button" className="new-remove" aria-label={`Remove new tag ${n}`} onClick={() => onRemoveNew?.(n)}>
                  <span aria-hidden="true">×</span>
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="tag-list">
        {list.map((t) => (
          <label key={t.id} className="tag-choice">
            <input
              type="checkbox"
              checked={on.has(t.id)}
              disabled={readOnly}
              onChange={(e) => onChange(list.filter((x) => (x.id === t.id ? e.target.checked : on.has(x.id))).map((x) => x.id))}
            />
            <span>{t.name}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
