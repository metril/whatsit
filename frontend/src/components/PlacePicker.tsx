import { useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { api } from "../api/client.ts";
import { usePlaces } from "../api/query.ts";
import type { Place } from "../api/types.ts";
import { pathOf, sameName, searchPlaces, showPath } from "../lib/places.ts";
import { useAction } from "../lib/useAction.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { Field } from "./Field.tsx";
import { Notice } from "./Notice.tsx";
import { Problem } from "./Problem.tsx";

export interface PickedPlace {
  id: string;
  path: string[];
}

interface Props {
  collectionId: string;
  /** The place that is chosen now, or null for none. */
  value: string | null;
  /** A place, or null for "No place yet". */
  onPick: (place: PickedPlace | null) => void;
  onClose: () => void;
}

const MAX_INDENT = 6; // deeper levels keep the same indent so long names still have room

function Branch({
  places,
  depth,
  open,
  toggle,
  chosen,
  choose,
}: {
  places: Place[];
  depth: number;
  open: Set<string>;
  toggle: (id: string) => void;
  chosen: string | null;
  choose: (id: string) => void;
}) {
  return (
    <ul className={depth > MAX_INDENT ? "picker-list picker-flat" : "picker-list"}>
      {places.map((place) => {
        const expanded = open.has(place.id);
        const has = place.children.length > 0;
        return (
          <li key={place.id}>
            <div className="picker-row" data-chosen={chosen === place.id || undefined}>
              {has ? (
                <button
                  type="button"
                  className="picker-twist"
                  aria-expanded={expanded}
                  aria-label={`${expanded ? "Collapse" : "Expand"} ${place.name}`}
                  onClick={() => toggle(place.id)}
                >
                  <span aria-hidden="true">{expanded ? "▾" : "▸"}</span>
                </button>
              ) : (
                <span className="picker-twist" aria-hidden="true" />
              )}
              <button
                type="button"
                className="picker-name"
                aria-pressed={chosen === place.id}
                onClick={() => choose(place.id)}
              >
                {place.name}
              </button>
            </div>
            {has && expanded && (
              <Branch places={place.children} depth={depth + 1} open={open} toggle={toggle} chosen={chosen} choose={choose} />
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function PlacePicker({ collectionId, value, onPick, onClose }: Props) {
  const places = usePlaces(collectionId);
  const client = useQueryClient();
  const tree = useMemo(() => places.data ?? [], [places.data]);
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<string | null>(value);
  const [open, setOpen] = useState<Set<string> | null>(null); // null: the first level only
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const create = useAction();
  const results = useRef<HTMLUListElement>(null);
  const listId = useId();

  const expanded = useMemo(() => open ?? new Set(tree.map((p) => p.id)), [open, tree]);
  const found = useMemo(() => (query.trim() ? searchPlaces(tree, query) : null), [tree, query]);
  const chosenPath = chosen ? pathOf(tree, chosen) : [];
  const gone = chosen !== null && places.data !== undefined && chosenPath.length === 0;
  const parent = gone ? null : chosen;
  const parentPath = parent ? chosenPath : [];
  const twins = useMemo(() => (adding ? sameName(tree, name) : []), [adding, tree, name]);
  // The same name under the same parent is refused by Homebox's rules here; elsewhere is allowed.
  const here = twins.find((p) => showPath(p.slice(0, -1)) === showPath(parentPath));
  const twin = here ?? twins[0];
  const twinParents = twin ? twin.slice(0, -1) : [];

  function toggle(id: string) {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setOpen(next);
  }
  const choose = (id: string) => setChosen(id);
  function use() {
    if (chosen && chosenPath.length > 0) onPick({ id: chosen, path: chosenPath });
  }
  function downFromSearch(e: KeyboardEvent) {
    if (e.key !== "ArrowDown") return;
    const first = results.current?.querySelector<HTMLElement>("button.picker-name");
    if (first) {
      e.preventDefault();
      first.focus();
    }
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (create.state.status === "busy" || !name.trim() || here) return;
    const done = await create.run(() => api.createPlace(collectionId, { name: name.trim(), parent_id: parent }));
    if (!done) return;
    await client.invalidateQueries({ queryKey: ["places", collectionId] });
    onPick({ id: done.value.id, path: [...parentPath, done.value.name] });
  }

  return (
    <Dialog title="Choose a place" onClose={onClose} tall>
      <div className="picker">
        {places.isError && <Problem error={places.error} onRetry={() => void places.refetch()} />}
        {places.isPending && (
          <div className="skeleton" role="status" aria-label="Loading places">
            <div className="bar lg" />
            <div className="bar" />
            <div className="bar sm" />
          </div>
        )}
        {places.data && !adding && (
          <>
            <Field
              label="Search places"
              type="search"
              autoComplete="off"
              spellCheck={false}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={downFromSearch}
              aria-controls={listId}
            />
            <div className="picker-scroll" id={listId}>
              <Button variant="quiet" wide className="picker-none" onClick={() => onPick(null)} data-current={value === null || undefined}>
                No place yet
              </Button>
              {found ? (
                found.length === 0 ? (
                  <p className="muted" role="status">No place matches “{query.trim()}”.</p>
                ) : (
                  <ul className="picker-list picker-found" ref={results}>
                    {found.map((hit) => (
                      <li key={hit.id}>
                        <div className="picker-row" data-chosen={chosen === hit.id || undefined}>
                          <button type="button" className="picker-name" aria-pressed={chosen === hit.id} onClick={() => choose(hit.id)}>
                            <span className="picker-leaf">{hit.path[hit.path.length - 1]}</span>
                            {hit.path.length > 1 && <span className="picker-where">{showPath(hit.path.slice(0, -1))}</span>}
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                )
              ) : tree.length === 0 ? (
                <p className="muted">This collection has no places yet. Add the first one below.</p>
              ) : (
                <Branch places={tree} depth={0} open={expanded} toggle={toggle} chosen={chosen} choose={choose} />
              )}
            </div>
            {gone && <Notice tone="error">That place is no longer in Homebox. Pick another.</Notice>}
            <div className="picker-foot">
              <p className="picker-here" aria-live="polite">
                {chosenPath.length > 0 ? <>Chosen: <strong>{showPath(chosenPath)}</strong></> : "Nothing chosen yet."}
              </p>
              <div className="dialog-actions">
                <Button onClick={() => { create.reset(); setAdding(true); }}>New place here</Button>
                <Button variant="primary" unavailable={chosenPath.length === 0} onClick={use}>Use this place</Button>
              </div>
            </div>
          </>
        )}
        {places.data && adding && (
          <form className="stack-s" onSubmit={submit} noValidate>
            <Field
              label="Name of the new place"
              value={name}
              autoComplete="off"
              maxLength={255}
              autoFocus
              onChange={(e) => { setName(e.target.value); if (create.state.status === "error") create.reset(); }}
              hint={parent ? <>It will go in <strong>{showPath(parentPath)}</strong>.</> : "It will go at the top level."}
            />
            {here && <Notice tone="error">{here[here.length - 1]} is already {parent ? "in this place" : "at the top level"}.</Notice>}
            {twin && !here && (
              <Notice>
                You already have a {twin[twin.length - 1]} {twinParents.length > 0 ? `in ${showPath(twinParents)}` : "at the top level"}
                {twins.length > 1 ? ` and ${twins.length - 1} more` : ""}. You can still add this one.
              </Notice>
            )}
            {create.state.status === "error" && <Notice tone="error">{create.state.message}</Notice>}
            <div className="dialog-actions">
              <Button onClick={() => setAdding(false)}>Back</Button>
              <Button type="submit" variant="primary" busy={create.state.status === "busy"} unavailable={!name.trim() || !!here}>
                {create.state.status === "busy" ? "Creating…" : "Create"}
              </Button>
            </div>
          </form>
        )}
      </div>
    </Dialog>
  );
}
