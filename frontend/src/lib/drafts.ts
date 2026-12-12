import { useState } from "react";

/**
 * Form drafts that exist only for fields the person touched, so untouched fields
 * always show what is saved. After a save, only the drafts that were sent are dropped.
 */
export function useDrafts<T extends object>() {
  const [draft, setDraft] = useState<Partial<T>>({});
  const set = <K extends keyof T>(key: K, value: T[K] | undefined) => setDraft((d) => ({ ...d, [key]: value }));
  const settle = (sent: Partial<T>) =>
    setDraft((d) => {
      const next = { ...d };
      for (const key of Object.keys(sent) as (keyof T)[]) if (Object.is(next[key], sent[key])) delete next[key];
      return next;
    });
  return { draft, set, settle };
}
