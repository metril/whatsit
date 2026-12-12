import type { Place } from "../api/types.ts";

export const SEPARATOR = " › ";

/** How two names are compared: trimmed, case and repeated spaces ignored. */
export const normalName = (name: string) => name.trim().replace(/\s+/g, " ").toLocaleLowerCase();

/** The names from the top down to the place, or [] when the place isn't in the tree. */
export function pathOf(tree: Place[], id: string): string[] {
  const walk = (level: Place[], above: string[]): string[] | null => {
    for (const place of level) {
      const here = [...above, place.name];
      if (place.id === id) return here;
      const found = walk(place.children, here);
      if (found) return found;
    }
    return null;
  };
  return walk(tree, []) ?? [];
}

export interface Flat {
  id: string;
  path: string[];
}

export function flatten(tree: Place[]): Flat[] {
  const out: Flat[] = [];
  const walk = (level: Place[], above: string[]) => {
    for (const place of level) {
      const path = [...above, place.name];
      out.push({ id: place.id, path });
      walk(place.children, path);
    }
  };
  walk(tree, []);
  return out;
}

/** The full paths of every place called `name`, wherever it is. */
export function sameName(tree: Place[], name: string): string[][] {
  const wanted = normalName(name);
  if (!wanted) return [];
  return flatten(tree)
    .filter((p) => normalName(p.path[p.path.length - 1]) === wanted)
    .map((p) => p.path);
}

/** Places whose path contains every word typed, in any part of any name. */
export function searchPlaces(tree: Place[], query: string): Flat[] {
  const words = normalName(query.replaceAll("›", " ")).split(" ").filter(Boolean);
  if (words.length === 0) return [];
  return flatten(tree).filter((p) => {
    const text = normalName(p.path.join(" "));
    return words.every((w) => text.includes(w));
  });
}

export const showPath = (path: string[]) => path.join(SEPARATOR);

/** The ids of the places above this one, from the top down; [] for a top-level place or an unknown id. */
export function ancestorIds(tree: Place[], id: string): string[] {
  const walk = (level: Place[], above: string[]): string[] | null => {
    for (const place of level) {
      if (place.id === id) return above;
      const found = walk(place.children, [...above, place.id]);
      if (found) return found;
    }
    return null;
  };
  return walk(tree, []) ?? [];
}

/** What is directly inside a place (null: the top level); [] for an unknown id. */
export function childrenOf(tree: Place[], id: string | null): Place[] {
  if (id === null) return tree;
  const walk = (level: Place[]): Place | null => {
    for (const place of level) {
      if (place.id === id) return place;
      const found = walk(place.children);
      if (found) return found;
    }
    return null;
  };
  return walk(tree)?.children ?? [];
}

export const MAX_LEVELS = 11; // Homebox shows the tree only this deep
