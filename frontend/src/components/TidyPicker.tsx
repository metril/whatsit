import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.ts";
import type { Candidate, Tidy } from "../api/types.ts";
import { useAction } from "../lib/useAction.ts";
import { Button } from "./Button.tsx";
import { Notice } from "./Notice.tsx";
import { PlacePicker } from "./PlacePicker.tsx";
import type { PickedPlace } from "./PlacePicker.tsx";
import { WhatsSent } from "./WhatsSent.tsx";

const CAP = 25;
type Scope = "all" | "place" | "search";

/** Choose what to tidy: all of a collection, a place, or a search. The worst items come first and are ticked. */
export function TidyPicker({
  collectionId,
  offline,
  paused,
  onStarted,
}: {
  collectionId: string;
  offline: boolean;
  paused: boolean;
  onStarted: (t: Tidy) => void;
}) {
  const [scope, setScope] = useState<Scope>("all");
  const [place, setPlace] = useState<PickedPlace | null>(null);
  const [inside, setInside] = useState(true);
  const [q, setQ] = useState("");
  const [asking, setAsking] = useState(false);
  const [shown, setShown] = useState<{
    items: Candidate[];
    total: number;
    capped?: boolean;
  } | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [photos, setPhotos] = useState(false);
  const [places, setPlaces] = useState(false);
  const look = useAction();
  const start = useAction();
  const head = useRef<HTMLHeadingElement>(null);

  const forget = () => setShown(null);
  // Focus follows the step that appeared, after the button pressed has gone.
  useEffect(() => {
    if (!shown) return;
    const t = setTimeout(() => head.current?.focus(), 0);
    return () => clearTimeout(t);
  }, [shown]);

  const body = {
    place_id: scope === "place" ? (place?.id ?? null) : null,
    inside,
    q: scope === "search" ? q.trim() || null : null,
  };
  const ready =
    scope === "all" ||
    (scope === "place" && !!place) ||
    (scope === "search" && q.trim() !== "");
  async function show() {
    if (offline || !ready) return;
    const done = await look.run(() => api.tidyPreview(collectionId, body));
    if (!done) return;
    setShown(done.value);
    setTicked(new Set(done.value.items.slice(0, CAP).map((c) => c.id)));
  }
  async function go() {
    if (offline || paused || ticked.size === 0) return;
    const ids =
      shown?.items.filter((c) => ticked.has(c.id)).map((c) => c.id) ?? [];
    const done = await start.run(() =>
      api.startTidy(collectionId, { item_ids: ids, photos, places }),
    );
    if (done) onStarted(done.value);
  }
  function flip(id: string, on: boolean) {
    setTicked((old) => {
      const next = new Set(old);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  return (
    <div className="tidy-picker">
      <fieldset className="tidy-scope" disabled={offline}>
        <legend>What to tidy</legend>
        {(
          [
            ["all", "The whole collection"],
            ["place", "A place"],
            ["search", "A search"],
          ] as const
        ).map(([v, text]) => (
          <label key={v} className="tidy-radio">
            <input
              type="radio"
              name="tidy-scope"
              checked={scope === v}
              onChange={() => (setScope(v), forget())}
            />
            {text}
          </label>
        ))}
      </fieldset>
      {scope === "place" && (
        <div className="tidy-where">
          <div className="row">
            <Button unavailable={offline} onClick={() => setAsking(true)}>
              Choose a place
            </Button>
            <span>{place ? place.path.join(" › ") : "No place chosen."}</span>
          </div>
          <label className="tidy-check">
            <input
              type="checkbox"
              checked={inside}
              disabled={offline}
              onChange={(e) => (setInside(e.target.checked), forget())}
            />
            Include places inside
          </label>
        </div>
      )}
      {scope === "search" && (
        <div className="field">
          <label htmlFor="tidy-q">Search</label>
          <input
            id="tidy-q"
            type="search"
            value={q}
            disabled={offline}
            maxLength={200}
            onChange={(e) => (setQ(e.target.value), forget())}
          />
        </div>
      )}
      {asking && (
        <PlacePicker
          collectionId={collectionId}
          value={place?.id ?? null}
          onPick={(p) => (setAsking(false), setPlace(p), forget())}
          onClose={() => setAsking(false)}
        />
      )}
      <div className="row">
        <Button
          busy={look.state.status === "busy"}
          unavailable={offline || !ready}
          onClick={() => void show()}
        >
          Show items
        </Button>
      </div>
      {look.state.status === "error" && (
        <Notice tone="error">{look.state.message}</Notice>
      )}

      {shown && (
        <section className="tidy-items" aria-label="Items">
          <h2 ref={head} tabIndex={-1}>
            Items to tidy
          </h2>
          {shown.items.length === 0 ? (
            <Notice>Nothing to tidy here.</Notice>
          ) : (
            <>
              <p className="state" role="status">
                {ticked.size} of {CAP} chosen
              </p>
              {shown.total > shown.items.length && (
                <p className="muted">
                  {shown.capped ? `At least ${shown.total}` : shown.total} match. The {shown.items.length} that need it
                  most are listed.
                </p>
              )}
              <ul className="tidy-list">
                {shown.items.map((c) => {
                  const on = ticked.has(c.id);
                  return (
                    <li key={c.id}>
                      <label className="tidy-pick">
                        <input
                          type="checkbox"
                          checked={on}
                          disabled={offline || (!on && ticked.size >= CAP)}
                          onChange={(e) => flip(c.id, e.target.checked)}
                        />
                        <span className="tidy-pick-text">
                          <strong>{c.name}</strong>{" "}
                          {c.place.length > 0 && (
                            <span className="muted">{c.place.join(" › ")}</span>
                          )}{" "}
                          {c.reasons.length > 0 && (
                            <span className="tidy-why">
                              {c.reasons.join(" · ")}
                            </span>
                          )}
                        </span>
                      </label>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </section>
      )}
      <div className="tidy-options">
        <label className="tidy-check">
          <input
            type="checkbox"
            checked={photos}
            onChange={(e) => setPhotos(e.target.checked)}
          />
          Look at photos too (costs more)
        </label>
        <label className="tidy-check">
          <input
            type="checkbox"
            checked={places}
            onChange={(e) => setPlaces(e.target.checked)}
          />
          Suggest places
        </label>
      </div>
      <div className="row">
        <Button
          variant="primary"
          busy={start.state.status === "busy"}
          unavailable={offline || paused || ticked.size === 0}
          onClick={() => void go()}
        >
          Suggest
        </Button>
        <WhatsSent />
      </div>
      {start.state.status === "error" && (
        <Notice tone="error">{start.state.message}</Notice>
      )}
    </div>
  );
}
