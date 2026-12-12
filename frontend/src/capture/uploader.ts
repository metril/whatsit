import { outbox as defaultOutbox, newId } from "./outbox.ts";
import type { Meta, Outbox } from "./outbox.ts";
import { PERSON_KEY } from "./person.ts";
import { ensured, sendShot, whoIs } from "./send.ts";
import type { Outcome } from "./send.ts";

export type Blocked = null | "offline" | "signed_out" | "reconnect" | "no_access" | "server_full" | "insecure";

const AT_ONCE = 2;
const LEASE_MS = 45_000;
const TIDY_MS = 10;

/** 1, 2, 4 ... 60 seconds. */
export const retryDelay = (tries: number) => Math.min(60, 2 ** Math.max(0, tries)) * 1000;

const tab = newId(); // names this page's leases

interface Status {
  blocked: Blocked;
}

/** One uploader per page; the lease on each photo keeps two pages (a tab and the installed app) from sending the same one. */
export function createUploader(outbox: Outbox = defaultOutbox) {
  let status: Status = { blocked: null };
  const watchers = new Set<() => void>();
  const setStatus = (blocked: Blocked) => {
    if (status.blocked === blocked) return;
    status = { blocked };
    for (const w of watchers) w();
  };

  function start(owner: number, hooks: { onPersonChanged?: () => void } = {}): () => void {
    let stopped = false;
    let ac = new AbortController();
    const inflight = new Set<string>();
    const tries = new Map<string, { n: number; at: number }>();
    const problems = new Map<string, { reason: "reconnect" | "server_full"; until: number; n: number }>();
    let hold: { reason: "signed_out" | "insecure"; until: number; n: number } | null = null;
    let offline = false;
    let halted = false; // someone else is signed in: nothing is sent until the owner is back
    let cache = ensured();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pumping = false;
    let again = false;

    const show = () => setStatus(hold?.reason ?? ([...problems.values()][0]?.reason as Blocked) ?? (halted ? "signed_out" : null) ?? (offline ? "offline" : null));

    function wake(ms: number) {
      clearTimeout(timer);
      timer = setTimeout(() => void pump(), Math.max(0, ms) + TIDY_MS);
    }

    function reset() {
      tries.clear();
      problems.clear();
      hold = null;
      cache = ensured();
    }

    /** The cookie says someone else now. Stop sending, drop what is in flight, and let the screen catch up. */
    function halt() {
      if (halted) return;
      halted = true;
      ac.abort();
      ac = new AbortController();
      cache = ensured();
      show();
      hooks.onPersonChanged?.();
    }

    async function pump(): Promise<void> {
      if (stopped) return;
      if (pumping) {
        again = true;
        return;
      }
      pumping = true;
      try {
        do {
          again = false;
          await fill();
        } while (again && !stopped);
      } catch {
        wake(retryDelay(3)); // the database could not be read: look again later, the photos are where they were
      } finally {
        pumping = false;
      }
    }

    async function fill() {
      if (halted) {
        const who = await whoIs(owner, ac.signal);
        if (stopped) return;
        if (who === "same") {
          halted = false;
          reset();
          show();
        } else {
          wake(retryDelay(5));
          return;
        }
      }
      const mine = (await outbox.meta()).filter((m) => m.owner === owner && m.state === "waiting");
      if (stopped) return;
      const now = Date.now();
      let next = Infinity;
      for (const m of mine) {
        if (inflight.size >= AT_ONCE) return; // workers call pump again as they finish
        if (inflight.has(m.id)) continue;
        const until = Math.max(tries.get(m.id)?.at ?? 0, problems.get(m.sessionId)?.until ?? 0, hold?.until ?? 0, m.lease && m.lease.by !== tab ? m.lease.until : 0);
        if (until > now) {
          next = Math.min(next, until);
          continue;
        }
        inflight.add(m.id);
        void work(m).finally(() => {
          inflight.delete(m.id);
          void pump();
        });
      }
      if (inflight.size === 0 && next < Infinity) wake(next - now);
    }

    function failed(m: Meta, offlineNow = false) {
      const n = (tries.get(m.id)?.n ?? 0) + 1;
      tries.set(m.id, { n, at: Date.now() + retryDelay(n - 1) });
      if (offlineNow) offline = true;
      show();
    }

    async function work(m: Meta) {
      const signal = ac.signal;
      const epoch = signal;
      const current = () => !stopped && ac.signal === epoch;
      let claimed = false;
      try {
        const who = await whoIs(owner, signal);
        if (!current()) return;
        if (who === "other") return halt();
        if (who === "signed_out") {
          const n = (hold?.n ?? 0) + 1;
          hold = { reason: "signed_out", until: Date.now() + retryDelay(n - 1), n };
          return show();
        }
        if (who === "offline" || who === "unknown") return failed(m, who === "offline");
        if (hold?.reason === "signed_out") hold = null;
        if (!(await outbox.claim(m.id, tab, LEASE_MS))) return failed(m);
        claimed = true;
        const shot = await outbox.take(m.id);
        if (!shot || shot.state !== "waiting" || shot.owner !== owner) return;
        const out: Outcome = await sendShot(shot, { signal, ensured: cache });
        if (!current()) return;
        if (out.ok) {
          // Before the row goes: the receipt matched (checked in sendShot), and the same person is still signed in.
          const again = await whoIs(owner, signal);
          if (!current()) return;
          if (again === "other") return halt();
          if (again !== "same") return failed(m); // cannot tell who the server saw: the row stays, the next try settles it
          await outbox.confirm(shot);
          tries.delete(m.id);
          problems.delete(shot.sessionId);
          offline = false;
          claimed = false;
          return show();
        }
        offline = out.kind === "retry" && !!out.offline;
        switch (out.kind) {
          case "retry":
            return failed(m, out.offline);
          case "person":
            return halt();
          case "signed_out":
          case "insecure": {
            const n = (hold?.n ?? 0) + 1;
            hold = { reason: out.kind, until: Date.now() + retryDelay(out.kind === "insecure" ? 6 : n - 1), n };
            return show();
          }
          case "reconnect":
          case "server_full": {
            const n = (problems.get(shot.sessionId)?.n ?? 0) + 1;
            problems.set(shot.sessionId, { reason: out.kind, until: Date.now() + retryDelay(n - 1), n });
            return show();
          }
          case "no_access": {
            claimed = false;
            const siblings = out.scope === "photo" ? [] : (await outbox.meta()).filter((x) => x.owner === owner && x.sessionId === m.sessionId && x.state === "waiting");
            const ids = out.scope === "photo" ? [m.id] : siblings.map((x) => x.id);
            return void (await outbox.refuse(ids, "no_access"));
          }
          case "refused":
            claimed = false;
            return void (await outbox.refuse([m.id], out.reason));
        }
      } catch {
        if (current()) failed(m); // the database or the network let go: the photo is still where it was
      } finally {
        if (claimed) void outbox.release(tab, m.id).catch(() => {});
      }
    }

    /** Something may have changed: try everything again now, after asking who is signed in. */
    function kick() {
      if (stopped) return;
      ac.abort(); // what was in flight answers to the old state: let it go and look again
      ac = new AbortController();
      reset();
      offline = false;
      show();
      void pump();
    }
    const onVisible = () => {
      if (document.visibilityState === "visible") kick();
    };
    const onStorage = (e: StorageEvent) => {
      if (e.key === PERSON_KEY || e.key === null) kick(); // another tab signed someone in or out
    };
    const onHide = () => {
      ac.abort();
      void outbox.release(tab).catch(() => {});
    };
    window.addEventListener("online", kick);
    window.addEventListener("focus", kick);
    window.addEventListener("pageshow", kick);
    window.addEventListener("storage", onStorage);
    window.addEventListener("pagehide", onHide);
    document.addEventListener("visibilitychange", onVisible);
    const unsubscribe = outbox.subscribe(() => void pump());
    void pump();

    return () => {
      stopped = true;
      clearTimeout(timer);
      ac.abort();
      unsubscribe();
      window.removeEventListener("online", kick);
      window.removeEventListener("focus", kick);
      window.removeEventListener("pageshow", kick);
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pagehide", onHide);
      document.removeEventListener("visibilitychange", onVisible);
      void outbox.release(tab).catch(() => {});
      setStatus(null);
    };
  }

  let stopLast: (() => void) | null = null;
  return {
    /** Starts sending this person's photos; returns stop(). Starting again stops the earlier one. */
    start(owner: number, hooks?: { onPersonChanged?: () => void }): () => void {
      stopLast?.();
      const stop = start(owner, hooks);
      const wrapped = () => {
        if (stopLast === wrapped) stopLast = null;
        stop();
      };
      stopLast = wrapped;
      return wrapped;
    },
    status: () => status,
    watch(w: () => void): () => void {
      watchers.add(w);
      return () => void watchers.delete(w);
    },
  };
}

export const uploader = createUploader();
