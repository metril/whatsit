import { useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { ItemHit } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Field } from "./Field.tsx";
import { ScanButton } from "./ScanButton.tsx";

export const SEARCH_WAIT_MS = 300;

/**
 * "Add to an item in Homebox": search the collection, choose one. The quantity box starts unticked:
 * the quantity only goes up when asked. It sits in the editor, not in a dialog of its own, because on a
 * phone the editor is already one.
 */
export function ItemPicker({
  search,
  collectionId,
  takeStill,
  quantity,
  suggested,
  onPick,
  onClose,
}: {
  /** Looks items up; the picker does not care whose list it is. */
  search: (q: string, signal: AbortSignal) => Promise<ItemHit[]>;
  /** Lets the person scan the item's label instead of searching. */
  collectionId?: string;
  takeStill?: () => Promise<Blob>;
  /** Without one, the quantity box is left out. */
  quantity?: number;
  /** The match that opened it: listed at once, and its name is the first search. */
  suggested?: ItemHit;
  /** Rejects with what to say if the choice was refused. */
  onPick: (item: ItemHit, addQuantity: boolean) => Promise<void>;
  onClose: () => void;
}) {
  const [query, setQuery] = useState(suggested?.name ?? "");
  const [found, setFound] = useState<{ q: string; hits: ItemHit[] } | null>(null);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [add, setAdd] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const boxId = useId();
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => input.current?.focus(), []);
  const lookup = useRef(search);
  lookup.current = search; // callers pass a new function each render; a search must not restart for that

  useEffect(() => {
    const q = query.trim();
    if (!q) return;
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      lookup.current(q, ctl.signal).then(
        (hits) => {
          setFound({ q, hits });
          setSearchError(null);
        },
        (e: unknown) => {
          if ((e as { code?: string } | null)?.code !== "aborted") setSearchError("The search didn't work. Try again.");
        },
      );
    }, SEARCH_WAIT_MS);
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  }, [query]);

  const q = query.trim();
  const hits = [...(suggested && q === suggested.name.trim() ? [suggested] : []), ...(found?.q === q ? found.hits : [])].filter((h, i, all) => all.findIndex((x) => x.id === h.id) === i);
  const searched = found?.q === q;

  async function choose(item: ItemHit) {
    setBusy(true);
    setProblem(null);
    try {
      await onPick(item, add && quantity !== undefined);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  function onKey(e: KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation(); // a viewer around the editor must not close with it
      onClose();
    }
  }

  return (
    <div className="item-picker" role="group" aria-label="Add to an item in Homebox" onKeyDown={onKey}>
      <Field ref={input} label="Search Homebox" hint="Matches names and descriptions, not notes." type="search" value={query} autoComplete="off" maxLength={100} onChange={(e) => setQuery(e.target.value)} />
      {quantity !== undefined && (
        <div className="check">
          <input id={boxId} type="checkbox" checked={add} onChange={(e) => setAdd(e.target.checked)} />
          <label htmlFor={boxId}>Add {quantity} to its quantity</label>
        </div>
      )}
      {collectionId && (
        <ScanButton
          collectionId={collectionId}
          label="Scan its label"
          takeStill={takeStill}
          onFound={async (scan) => {
            if (!scan.item) throw new Error("That label is for a place, not an item.");
            await onPick(scan.item, add && quantity !== undefined);
          }}
        />
      )}
      {searchError && <p className="field-error" role="alert">{searchError}</p>}
      {searched && hits.length === 0 && <p className="muted">Nothing found</p>}
      {hits.length > 0 && (
        <ul className="item-hits" aria-label="Items in Homebox">
          {hits.map((h) => (
            <li key={h.id}>
              <Button busy={busy} className="item-hit" onClick={() => void choose(h)}>
                <span>{h.name}</span>
                {h.place && <span className="muted">{h.place}</span>}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {problem && <p className="field-error" role="alert">{problem}</p>}
      <div className="row">
        <Button variant="quiet" onClick={onClose}>Cancel</Button>
      </div>
    </div>
  );
}
