import { useCallback, useEffect, useRef, useState } from "react";
import { outbox } from "./outbox.ts";
import type { Meta } from "./outbox.ts";
import { PERSON_KEY, person } from "./person.ts";
import { uploader } from "./uploader.ts";
import type { Blocked } from "./uploader.ts";

export interface OutboxStatus {
  count: number;
  others: { name: string; count: number }[];
  blocked: Blocked;
  /** Without bytes: a photo that can't be sent is shown, saved or removed from here. */
  refused: Meta[];
}

const none: OutboxStatus = { count: 0, others: [], blocked: null, refused: [] };

/** What is on this phone for the signed-in person, and what is stopping it. Reads no photo bytes. */
export function useOutbox(): OutboxStatus {
  const [status, setStatus] = useState<OutboxStatus>(none);
  const latest = useRef(0);
  const refresh = useCallback(async () => {
    const mine = ++latest.current;
    let all: Meta[] = [];
    try {
      all = await outbox.meta();
    } catch {
      /* unreadable: show what the uploader knows */
    }
    if (mine !== latest.current) return;
    const me = person.recall()?.id;
    const own = all.filter((m) => m.owner === me);
    const others = new Map<number, { name: string; count: number }>();
    for (const m of all) if (m.owner !== me) others.set(m.owner, { name: m.ownerName, count: (others.get(m.owner)?.count ?? 0) + 1 });
    const refused = own.filter((m) => m.state === "refused");
    const blocked = uploader.status().blocked ?? (refused.some((m) => m.reason === "no_access") ? "no_access" : null);
    setStatus({ count: own.length, others: [...others.values()], blocked, refused });
  }, []);
  useEffect(() => {
    const gen = latest;
    void refresh();
    const off = [outbox.subscribe(() => void refresh()), uploader.watch(() => void refresh())];
    const onStorage = (e: StorageEvent) => e.key === PERSON_KEY && void refresh();
    window.addEventListener("storage", onStorage);
    window.addEventListener("online", () => void refresh());
    return () => {
      gen.current++;
      off.forEach((f) => f());
      window.removeEventListener("storage", onStorage);
    };
  }, [refresh]);
  return status;
}
