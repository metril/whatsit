import { useState } from "react";
import { useCollections } from "../api/query.ts";

export const TIDY_KEY = "whatsit.tidyCollection";

const read = (key: string) => {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
};

/** The collection a person last chose on a page, or the only one there is. */
export function useChosenCollection(key: string) {
  const query = useCollections();
  const list = query.data?.collections;
  const [kept, setKept] = useState(() => read(key));
  const chosen = list ? (list.find((c) => c.id === kept) ?? (list.length === 1 ? list[0] : null)) : null;
  function choose(id: string) {
    setKept(id);
    try {
      localStorage.setItem(key, id);
    } catch {
      /* storage refused: the choice lasts until the page closes */
    }
  }
  return { query, list, chosen, choose };
}
