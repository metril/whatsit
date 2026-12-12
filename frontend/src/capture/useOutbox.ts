import { useCallback, useEffect, useRef, useState } from "react";
import { outbox } from "./outbox.ts";
import type { Meta } from "./outbox.ts";
import { PERSON_KEY } from "./person.ts";
import { uploader } from "./uploader.ts";
import type { Blocked } from "./uploader.ts";

export interface OutboxStatus {
  count: number;
  /** Photos of this person that the server will not take, until they decide. */
  refusedCount: number;
  others: { id: number; name: string; count: number }[];
  blocked: Blocked;
  /** The phone's storage can't be read, so what is on it is not known. */
  unreadable: boolean;
  /** Without bytes: a photo that can't be sent is shown, saved or removed from here. */
  refused: Meta[];
}

const none: OutboxStatus = { count: 0, refusedCount: 0, others: [], blocked: null, unreadable: false, refused: [] };
const LOOK_AGAIN_MS = 15_000;

/** What is on this phone for this person, and what is stopping it. Reads no photo bytes. */
export function useOutbox(me: number): OutboxStatus {
  const [status, setStatus] = useState<OutboxStatus>(none);
  const latest = useRef(0);
  const again = useRef<ReturnType<typeof setTimeout>>(undefined);
  const refresh = useCallback(async () => {
    const mine = ++latest.current;
    clearTimeout(again.current);
    let all: Meta[] = [];
    let unreadable = false;
    try {
      all = await outbox.meta();
    } catch {
      unreadable = true; // private browsing, a newer database, a blocked open: say so, never "no photos"
      again.current = setTimeout(() => void refresh(), LOOK_AGAIN_MS);
    }
    if (mine !== latest.current) return;
    const own = all.filter((m) => m.owner === me);
    const others = new Map<number, { id: number; name: string; count: number }>();
    for (const m of all) if (m.owner !== me) others.set(m.owner, { id: m.owner, name: m.ownerName, count: (others.get(m.owner)?.count ?? 0) + 1 });
    const refused = own.filter((m) => m.state === "refused");
    const blocked = uploader.status().blocked ?? (refused.some((m) => m.reason === "no_access") ? "no_access" : null);
    setStatus({ count: own.length, refusedCount: refused.length, others: [...others.values()], blocked, unreadable, refused });
  }, [me]);
  useEffect(() => {
    const gen = latest;
    void refresh();
    const onStorage = (e: StorageEvent) => e.key === PERSON_KEY && void refresh();
    const onOnline = () => void refresh();
    const off = [outbox.subscribe(() => void refresh()), uploader.watch(() => void refresh())];
    window.addEventListener("storage", onStorage);
    window.addEventListener("online", onOnline);
    return () => {
      gen.current++;
      clearTimeout(again.current);
      off.forEach((f) => f());
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("online", onOnline);
    };
  }, [refresh]);
  return status;
}
