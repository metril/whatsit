import { outbox as defaultOutbox, newId } from "./outbox.ts";
import { isFull } from "./outbox.ts";
import type { Meta, Outbox } from "./outbox.ts";
import { PERSON_KEY } from "./person.ts";
import { ensured, sendShot, whoIs } from "./send.ts";
import type { Outcome } from "./send.ts";

export type Blocked = null | "offline" | "signed_out" | "reconnect" | "no_access" | "server_full" | "insecure" | "retrying";

const AT_ONCE = 2;
const LEASE_MS = 45_000;
const WAKE_MAX_MS = 60_000; // a timer longer than a browser allows fires at once, over and over
const TIDY_MS = 10;
const STALE_MS = 30_000; // a try this old is given up when the phone is back online or on screen: its link is probably dead

/** 1, 2, 4 ... 60 seconds. */
export const retryDelay = (tries: number) => Math.min(60, 2 ** Math.max(0, tries)) * 1000;

/** For waits: the page's own stopwatch, so a clock set back (or forward) while it is open changes nothing. Leases use the real clock, as other tabs must agree. */
const mono = () => performance.now();

const tab = newId(); // names this page's leases

interface Status {
  blocked: Blocked;
}

/** One uploader per page; the lease on each photo keeps two pages (a tab and the installed app) from sending the same one. */
export function createUploader(outbox: Outbox = defaultOutbox, opts: { retry?: (tries: number) => number; leaseMs?: number; staleMs?: number } = {}) {
  const retry = opts.retry ?? retryDelay;
  const leaseMs = opts.leaseMs ?? LEASE_MS;
  const staleMs = opts.staleMs ?? STALE_MS;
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
    // One abort per try, so a try that has gone quiet can be let go without touching the others.
    const attempts = new Map<string, { ctl: AbortController; since: number; stale: boolean }>();
    const tries = new Map<string, { n: number; at: number }>();
    const problems = new Map<string, { reason: "reconnect" | "server_full"; until: number; n: number }>();
    let hold: { reason: "signed_out" | "insecure"; until: number; n: number } | null = null;
    // What the last failure looked like: no answer at all, or an answer that is not a good one.
    let trouble: null | "offline" | "retrying" = null;
    // One shared wait for failures that are not about one photo. After it, a single photo is tried to see if the server is back.
    let net = { n: 0, until: 0 };
    let probing: string | null = null; // the one photo being tried while the server is failing
    let halted = false; // someone else is signed in: nothing is sent until the owner is back
    let cache = ensured();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pumping = false;
    let again = false;

    const show = () => setStatus(hold?.reason ?? ([...problems.values()][0]?.reason as Blocked) ?? (halted ? "signed_out" : null) ?? trouble);

    function wake(ms: number) {
      clearTimeout(timer);
      timer = setTimeout(() => void pump(), Math.min(Math.max(0, ms), WAKE_MAX_MS) + TIDY_MS);
    }

    /** Forget every wait, so the next pass tries everything now. */
    function clearWaits() {
      tries.clear();
      problems.clear();
      hold = null;
      net = { n: 0, until: 0 };
    }

    function reset() {
      clearWaits();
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
        wake(retry(3)); // the database could not be read: look again later, the photos are where they were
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
          wake(retry(5));
          return;
        }
      }
      const mine = (await outbox.meta()).filter((m) => m.owner === owner && m.state === "waiting");
      if (stopped) return;
      const now = mono();
      const wall = Date.now();
      // Waits for photos that are gone must not keep showing.
      const ids = new Set(mine.map((m) => m.id));
      const sessions = new Set(mine.map((m) => m.sessionId));
      for (const k of tries.keys()) if (!ids.has(k) && !inflight.has(k)) tries.delete(k);
      let changed = false;
      for (const k of problems.keys())
        if (!sessions.has(k)) {
          problems.delete(k);
          changed = true;
        }
      if (mine.length === 0 && inflight.size === 0 && (trouble || hold)) {
        trouble = null;
        hold = null;
        net = { n: 0, until: 0 };
        changed = true;
      }
      if (changed) show();
      // While the server is failing, one photo at a time, the one tried least: a photo that always fails cannot hold up the rest.
      const failing = net.n > 0;
      const order = failing ? [...mine].sort((a, b) => (tries.get(a.id)?.n ?? 0) - (tries.get(b.id)?.n ?? 0)) : mine;
      let next = Infinity;
      if (failing && net.until > now) next = net.until;
      for (const m of net.until > now ? [] : order) {
        if (inflight.size >= AT_ONCE || (failing && probing)) break; // workers call pump again as they finish
        if (inflight.has(m.id)) continue;
        // A lease that ends further away than a lease lasts came from a clock that was wrong: it holds nothing.
        const held = m.lease && m.lease.by !== tab && m.lease.until <= wall + leaseMs ? m.lease.until - wall + now : 0;
        const until = Math.max(tries.get(m.id)?.at ?? 0, problems.get(m.sessionId)?.until ?? 0, hold?.until ?? 0, held);
        if (until > now) {
          next = Math.min(next, until);
          continue;
        }
        inflight.add(m.id);
        if (failing) probing = m.id;
        void work(m).finally(() => {
          inflight.delete(m.id);
          if (probing === m.id) probing = null;
          void pump();
        });
      }
      if (next < Infinity) wake(next - now); // also while others are in flight: a stalled one must not hold the rest
    }

    function failed(m: Meta, offlineNow = false) {
      const n = (tries.get(m.id)?.n ?? 0) + 1;
      const now = mono();
      tries.set(m.id, { n, at: now + retry(n - 1) });
      if (now >= net.until) net = { n: net.n + 1, until: now + retry(net.n) }; // a second failure in the same window counts once
      trouble = offlineNow ? "offline" : "retrying";
      show();
    }

    async function work(m: Meta) {
      const epoch = ac.signal;
      const attempt = { ctl: new AbortController(), since: mono(), stale: false };
      const onEpochEnd = () => attempt.ctl.abort();
      epoch.addEventListener("abort", onEpochEnd, { once: true });
      attempts.set(m.id, attempt);
      const signal = attempt.ctl.signal;
      const current = () => !stopped && ac.signal === epoch;
      let claimed = false;
      let renew: ReturnType<typeof setInterval> | undefined;
      try {
        const who = await whoIs(owner, signal);
        if (!current() || attempt.stale) return;
        if (who === "other") return halt();
        if (who === "signed_out") {
          const n = (hold?.n ?? 0) + 1;
          hold = { reason: "signed_out", until: mono() + retry(n - 1), n };
          return show();
        }
        if (who === "offline" || who === "unknown") return failed(m, who === "offline");
        if (hold?.reason === "signed_out") hold = null;
        try {
          if (!(await outbox.claim(m.id, tab, leaseMs))) {
            // Another tab has it, or it was just moved or refused. Not a problem with the server: look again soon.
            tries.set(m.id, { n: tries.get(m.id)?.n ?? 0, at: mono() + retry(0) });
            return;
          }
          claimed = true;
          renew = setInterval(() => void outbox.claim(m.id, tab, leaseMs).catch(() => {}), leaseMs / 3); // a long upload keeps its lease
        } catch (e) {
          if (!isFull(e)) throw e;
          // A full phone cannot write the lease. Going without it risks a double send, which the server answers the same way.
        }
        const shot = await outbox.take(m.id);
        if (!shot || shot.state !== "waiting" || shot.owner !== owner) return;
        const out: Outcome = await sendShot(shot, { signal, ensured: cache });
        if (!current() || attempt.stale) return;
        if (out.ok) {
          // Before the row goes: the receipt matched (checked in sendShot), and the same person is still signed in.
          const again = await whoIs(owner, signal);
          if (!current() || attempt.stale) return;
          if (again === "other") return halt();
          if (again !== "same") return failed(m); // cannot tell who the server saw: the row stays, the next try settles it
          await outbox.confirm(shot);
          tries.delete(m.id);
          problems.delete(shot.sessionId);
          trouble = null;
          net = { n: 0, until: 0 };
          claimed = false;
          return show();
        }
        switch (out.kind) {
          case "retry":
            return failed(m, out.offline);
          case "person":
            return halt();
          case "signed_out":
          case "insecure": {
            const n = (hold?.n ?? 0) + 1;
            hold = { reason: out.kind, until: mono() + retry(out.kind === "insecure" ? 6 : n - 1), n };
            return show();
          }
          case "reconnect":
          case "server_full": {
            const n = (problems.get(shot.sessionId)?.n ?? 0) + 1;
            problems.set(shot.sessionId, { reason: out.kind, until: mono() + retry(n - 1), n });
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
        if (current() && !attempt.stale) failed(m); // the database or the network let go: the photo is still where it was
      } finally {
        epoch.removeEventListener("abort", onEpochEnd);
        attempts.delete(m.id);
        clearInterval(renew);
        if (claimed) void outbox.release(tab, m.id).catch(() => {});
      }
    }

    /** Someone else may be signed in now (another tab): drop what is in flight and ask again. */
    function kick() {
      if (stopped) return;
      ac.abort(); // what was in flight answers to the old state: let it go and look again
      ac = new AbortController();
      reset();
      trouble = null;
      show();
      void pump();
    }
    /** Back on screen or online: try again now. What is in flight carries on, unless it turns out someone else is signed in. */
    function refresh() {
      if (stopped) return;
      clearWaits();
      trouble = null;
      for (const a of attempts.values())
        if (mono() - a.since > staleMs) {
          a.stale = true; // not a failure: it is sent again at once
          a.ctl.abort();
        }
      show();
      void pump();
      const signal = ac.signal;
      void whoIs(owner, signal).then((who) => {
        if (!stopped && who === "other" && ac.signal === signal) halt();
      });
    }
    const onVisible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    const onStorage = (e: StorageEvent) => {
      if (e.key === PERSON_KEY || e.key === null) kick(); // another tab signed someone in or out
    };
    const onHide = () => {
      ac.abort();
      void outbox.release(tab).catch(() => {});
    };
    window.addEventListener("online", refresh);
    window.addEventListener("focus", refresh);
    window.addEventListener("pageshow", refresh);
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
      window.removeEventListener("online", refresh);
      window.removeEventListener("focus", refresh);
      window.removeEventListener("pageshow", refresh);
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
