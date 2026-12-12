import type { Tag } from "../api/types.ts";

/** Tags of the collection to tick. A tag the item already has stays in the list even if Homebox no longer lists it. */
export function TagPicker({ chosen, all, readOnly, onChange }: { chosen: Tag[]; all: Tag[] | undefined; readOnly?: boolean; onChange: (ids: string[]) => void }) {
  const list = [...(all ?? [])];
  for (const t of chosen) if (!list.some((x) => x.id === t.id)) list.push(t);
  const on = new Set(chosen.map((t) => t.id));
  return (
    <fieldset className="tag-picker">
      <legend>Tags</legend>
      {list.length === 0 && <p className="muted">{all === undefined ? "Loading tags…" : "This collection has no tags."}</p>}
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
