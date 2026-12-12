import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent, MouseEvent } from "react";
import { api } from "../api/client.ts";
import { usePlaces } from "../api/query.ts";
import type { Place } from "../api/types.ts";
import { MAX_LEVELS, ancestorIds, childrenOf, normalName, pathOf, sameName, searchPlaces, showPath } from "../lib/places.ts";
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
const MAX_HITS = 100;

/** One line of the list, as the keyboard sees it. */
interface Row {
  id: string;
  parent: string | null;
  has: boolean;
  open: boolean;
}

function Branch({
  places,
  level,
  open,
  chosen,
  rovingId,
  domId,
}: {
  places: Place[];
  level: number;
  open: Set<string>;
  chosen: string | null;
  rovingId: string | null;
  domId: (id: string) => string;
}) {
  return (
    <ul role={level === 1 ? "tree" : "group"} aria-label={level === 1 ? "Places" : undefined} className={level > MAX_INDENT ? "picker-list picker-flat" : "picker-list"}>
      {places.map((place) => {
        const has = place.children.length > 0;
        const expanded = open.has(place.id);
        return (
          <li
            key={place.id}
            id={domId(place.id)}
            role="treeitem"
            data-id={place.id}
            aria-level={level}
            aria-expanded={has ? expanded : undefined}
            aria-selected={chosen === place.id}
            aria-labelledby={`${domId(place.id)}-name`}
            tabIndex={rovingId === place.id ? 0 : -1}
          >
            <div className="picker-row" data-chosen={chosen === place.id || undefined}>
              <span className="picker-twist" aria-hidden="true" data-twist={has ? place.id : undefined}>
                {has ? (expanded ? "▾" : "▸") : ""}
              </span>
              <span className="picker-name" id={`${domId(place.id)}-name`}>{place.name}</span>
            </div>
            {has && expanded && (
              <Branch places={place.children} level={level + 1} open={open} chosen={chosen} rovingId={rovingId} domId={domId} />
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
  const [opened, setOpened] = useState<Set<string> | null>(null); // null: the default, until the person folds something
  const [active, setActive] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const create = useAction();
  const sending = useRef(false);
  const newButton = useRef<HTMLButtonElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const focusAfter = useRef<string | null>(null);
  const backToNew = useRef(false);
  const scrolled = useRef(false);
  const base = useId();
  const domId = (id: string) => `${base}-${id}`;

  // The first level is open, and so is every parent of the current place.
  const standard = useMemo(() => {
    const ids = new Set(tree.map((p) => p.id));
    if (value) for (const id of ancestorIds(tree, value)) ids.add(id);
    return ids;
  }, [tree, value]);
  const expanded = opened ?? standard;

  const hits = useMemo(() => (query.trim() ? searchPlaces(tree, query) : null), [tree, query]);
  const shown = hits?.slice(0, MAX_HITS) ?? null;

  // Every line the keyboard can reach, in order.
  const rows = useMemo<Row[]>(() => {
    if (shown) return shown.map((h) => ({ id: h.id, parent: null, has: false, open: false }));
    const out: Row[] = [];
    const walk = (level: Place[], parent: string | null) => {
      for (const p of level) {
        const open = expanded.has(p.id) && p.children.length > 0;
        out.push({ id: p.id, parent, has: p.children.length > 0, open });
        if (open) walk(p.children, p.id);
      }
    };
    walk(tree, null);
    return out;
  }, [shown, tree, expanded]);

  const rovingId = (active && rows.some((r) => r.id === active) ? active : null) ?? (chosen && rows.some((r) => r.id === chosen) ? chosen : null) ?? rows[0]?.id ?? null;

  const chosenPath = chosen ? pathOf(tree, chosen) : [];
  const gone = chosen !== null && places.data !== undefined && chosenPath.length === 0;
  const parent = gone ? null : chosen;
  const parentPath = parent ? chosenPath : [];
  const siblings = useMemo(() => (adding ? childrenOf(tree, parent) : []), [adding, tree, parent]);
  const wanted = normalName(name);
  // Same name in the same place (by id, not by what the parents are called) is refused; elsewhere is fine.
  const here = adding && wanted ? siblings.find((p) => normalName(p.name) === wanted) : undefined;
  const elsewhere = useMemo(() => (adding ? sameName(tree, name) : []), [adding, tree, name]);
  const twin = here ? undefined : elsewhere[0];
  const tooDeep = parentPath.length >= MAX_LEVELS;

  // Focus follows the arrow keys; nothing else moves it.
  useEffect(() => {
    if (focusAfter.current) {
      // Not the browser's own scroll: the item includes everything folded open below it.
      const item = document.getElementById(domId(focusAfter.current));
      item?.focus({ preventScroll: true });
      item?.querySelector(":scope > .picker-row")?.scrollIntoView?.({ block: "nearest" });
      focusAfter.current = null;
    }
  });
  // The dialog opens before the places arrive, so its first focus lands on the dialog itself.
  // With a keyboard-and-mouse device the search box takes over then; a phone keeps its keyboard down.
  useEffect(() => {
    if (!places.data || adding || scrolled.current) return;
    const at = document.activeElement;
    const idle = !at || at === document.body || at.getAttribute("role") === "dialog";
    const fine = window.matchMedia?.("(pointer: fine)").matches ?? true;
    if (idle && fine) searchBox.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [places.data]);
  // Opening: bring the current place into view once.
  useEffect(() => {
    if (!places.data || scrolled.current) return;
    scrolled.current = true;
    if (value) document.getElementById(domId(value))?.querySelector(":scope > .picker-row")?.scrollIntoView?.({ block: "center" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [places.data]);
  useEffect(() => {
    if (!adding && backToNew.current) {
      backToNew.current = false;
      newButton.current?.focus();
    }
  }, [adding]);

  function go(id: string | null) {
    if (!id) return;
    focusAfter.current = id;
    setActive(id);
  }
  function fold(id: string, open: boolean) {
    const next = new Set(expanded);
    if (open) next.add(id);
    else next.delete(id);
    setOpened(next);
  }
  const toggle = (id: string) => fold(id, !expanded.has(id));
  const choose = (id: string) => {
    setChosen(id);
    setActive(id);
  };
  function confirmChoice() {
    if (chosen && chosenPath.length > 0) onPick({ id: chosen, path: chosenPath });
  }

  function onListKey(e: KeyboardEvent) {
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-id]");
    const id = el?.dataset.id;
    if (!id) return;
    const at = rows.findIndex((r) => r.id === id);
    if (at < 0) return;
    const row = rows[at];
    const move = (to: string | undefined) => {
      e.preventDefault();
      go(to ?? id);
    };
    switch (e.key) {
      case "ArrowDown": return move(rows[at + 1]?.id);
      case "ArrowUp": return move(rows[at - 1]?.id);
      case "Home": return move(rows[0]?.id);
      case "End": return move(rows[rows.length - 1]?.id);
      case "ArrowRight":
        if (!shown && row.has && !row.open) {
          e.preventDefault();
          fold(id, true);
        } else if (!shown && row.open) move(rows[at + 1]?.id);
        return;
      case "ArrowLeft":
        if (!shown && row.open) {
          e.preventDefault();
          fold(id, false);
        } else if (!shown && row.parent) move(row.parent);
        return;
      case "Enter":
        e.preventDefault();
        if (id === chosen) confirmChoice();
        else choose(id);
        return;
      case " ":
        e.preventDefault();
        choose(id);
    }
  }
  // One handler for the whole list: the fold arrow folds, anywhere else on a line chooses it.
  function onListClick(e: MouseEvent) {
    const target = e.target as HTMLElement;
    const twist = target.closest<HTMLElement>("[data-twist]")?.dataset.twist;
    if (twist) return toggle(twist);
    const id = target.closest<HTMLElement>("[data-id]")?.dataset.id;
    if (id) choose(id);
  }
  function downFromSearch(e: KeyboardEvent) {
    if (e.key !== "ArrowDown" || !rovingId) return;
    e.preventDefault();
    go(rovingId);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (sending.current || create.state.status === "busy" || !name.trim() || here || tooDeep) return;
    sending.current = true;
    try {
      const done = await create.run(() => api.createPlace(collectionId, { name: name.trim(), parent_id: parent }));
      // Whatever happened, the tree is looked at again (a lost answer may still have made the place).
      // Nothing waits for it: Create must work again at once.
      void client.invalidateQueries({ queryKey: ["places", collectionId] });
      if (done) onPick({ id: done.value.id, path: [...parentPath, done.value.name] });
    } finally {
      sending.current = false;
    }
  }

  const twinParents = twin ? twin.slice(0, -1) : [];
  const listId = `${base}-list`;

  return (
    <Dialog title="Choose a place" onClose={onClose} tall focusSelf>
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
              ref={searchBox}
              label="Search places"
              type="search"
              autoComplete="off"
              spellCheck={false}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={downFromSearch}
              aria-controls={listId}
            />
            <div className="picker-scroll" id={listId} onKeyDown={onListKey} onClick={onListClick}>
              <Button variant="quiet" wide className="picker-none" onClick={() => onPick(null)} data-current={value === null || undefined}>
                No place yet
              </Button>
              {hits ? (
                hits.length === 0 ? (
                  <p className="muted" role="status">No place matches “{query.trim()}”.</p>
                ) : (
                  <>
                    <p className="muted" role="status" aria-live="polite">
                      {hits.length > MAX_HITS ? `Showing ${MAX_HITS} of ${hits.length}. Keep typing to narrow it.` : `${hits.length} ${hits.length === 1 ? "place matches" : "places match"}.`}
                    </p>
                    <ul role="listbox" aria-label="Matching places" className="picker-list picker-found">
                      {shown!.map((hit) => (
                        <li
                          key={hit.id}
                          id={domId(hit.id)}
                          role="option"
                          data-id={hit.id}
                          aria-selected={chosen === hit.id}
                          tabIndex={rovingId === hit.id ? 0 : -1}
                        >
                          <div className="picker-row" data-chosen={chosen === hit.id || undefined}>
                            <span className="picker-name">
                              <span className="picker-leaf">{hit.path[hit.path.length - 1]}</span>
                              {hit.path.length > 1 && <span className="picker-where">{showPath(hit.path.slice(0, -1))}</span>}
                            </span>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </>
                )
              ) : tree.length === 0 ? (
                <p className="muted">This collection has no places yet. Add the first one below.</p>
              ) : (
                <Branch places={tree} level={1} open={expanded} chosen={chosen} rovingId={rovingId} domId={domId} />
              )}
            </div>
            {gone && <Notice tone="error">That place is no longer in Homebox. Pick another.</Notice>}
            <div className="picker-foot">
              <p className="picker-here" aria-live="polite">
                {chosenPath.length > 0 ? <>Chosen: <strong>{showPath(chosenPath)}</strong></> : "Nothing chosen yet."}
              </p>
              <div className="dialog-actions">
                <Button ref={newButton} onClick={() => { create.reset(); setAdding(true); }}>New place here</Button>
                <Button variant="primary" unavailable={chosenPath.length === 0} onClick={confirmChoice}>Use this place</Button>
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
            {tooDeep && <Notice tone="error">Homebox shows places only {MAX_LEVELS} levels deep, so nothing can be added inside this one.</Notice>}
            {here && <Notice tone="error">{here.name} is already {parent ? "in this place" : "at the top level"}.</Notice>}
            {twin && (
              <Notice>
                You already have a {twin[twin.length - 1]} {twinParents.length > 0 ? `in ${showPath(twinParents)}` : "at the top level"}
                {elsewhere.length > 1 ? ` and ${elsewhere.length - 1} more` : ""}. You can still add this one.
              </Notice>
            )}
            {create.state.status === "error" && <Notice tone="error">{create.state.message}</Notice>}
            <div className="dialog-actions">
              <Button onClick={() => { backToNew.current = true; setAdding(false); }}>Back</Button>
              <Button type="submit" variant="primary" busy={create.state.status === "busy"} unavailable={!name.trim() || !!here || tooDeep}>
                {create.state.status === "busy" ? "Creating…" : "Create"}
              </Button>
            </div>
          </form>
        )}
      </div>
    </Dialog>
  );
}
