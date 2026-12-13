import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IDBFactory, IDBObjectStore } from "fake-indexeddb";
import { hooks, limits } from "../api/client.ts";
import { createOutbox } from "./outbox.ts";
import type { Outbox } from "./outbox.ts";
import { createUploader, retryDelay } from "./uploader.ts";
import { fakeUploads, shot } from "../test/uploads.ts";

let o: Outbox;
let stop: () => void = () => {};
let up: ReturnType<typeof createUploader>;
beforeEach(() => {
  const idb = new IDBFactory();
  o = createOutbox({ idb: () => idb });
  up = createUploader(o);
});
const defaults = { ...limits };
afterEach(() => {
  stop();
  Object.assign(limits, defaults);
  vi.restoreAllMocks();
});
const fast = () => createUploader(o, { retry: () => 60 });

const rows = async () => (await o.meta()).length;
const begin = (owner = 1, onPersonChanged?: () => void) => (stop = up.start(owner, { onPersonChanged }));
const nudge = () => window.dispatchEvent(new Event("online"));

describe("uploader", () => {
  it("lost signal: photos wait, then upload in order", async () => {
    const s = fakeUploads(1);
    s.offline = true;
    const list = [shot(), shot(), shot()];
    for (const x of list) await o.keep(x);
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("offline"));
    expect(await rows()).toBe(3);
    s.offline = false;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.stored.slice(0, 2).sort()).toEqual(list.slice(0, 2).map((x) => x.id).sort()); // two at a time, oldest first
    expect(s.stored[2]).toBe(list[2].id);
  });

  it("expired sign-in: photos wait, the screen stays, and they upload after signing in", async () => {
    const s = fakeUploads(null);
    const screen = vi.fn();
    hooks.onUnauthorized = screen;
    await o.keep(shot());
    const changed = vi.fn();
    begin(1, changed);
    await vi.waitFor(() => expect(up.status().blocked).toBe("signed_out"));
    expect(screen).not.toHaveBeenCalled();
    expect(changed).not.toHaveBeenCalled();
    expect(await rows()).toBe(1);
    s.me = 1;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(up.status().blocked).toBeNull();
    hooks.onUnauthorized = () => {};
  });

  it("server out of space: photos stay on the phone and upload later", async () => {
    const s = fakeUploads(1);
    s.fail = [{ status: 507, code: "server_full" }];
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("server_full"));
    expect(await rows()).toBe(1);
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("server restarts mid-upload: one photo, no loss", async () => {
    const s = fakeUploads(1);
    s.dropAnswer = 1;
    const x = shot();
    await o.keep(x);
    begin();
    await vi.waitFor(() => expect(s.stored).toHaveLength(1));
    expect(await rows()).toBe(1); // no receipt, so the row stays
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.photos.size).toBe(1);
  });

  it.each(["sha", "bytes"] as const)("keeps the photo when the receipt is wrong or cut off (%s)", async (how) => {
    const s = fakeUploads(1);
    s.tamper = how;
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(s.stored).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 100));
    expect(await rows()).toBe(1);
    s.tamper = null;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("never sends one person's photos as another", async () => {
    const s = fakeUploads(1);
    const mine = shot({ owner: 1 });
    const hers = shot({ owner: 2, ownerName: "Hana" });
    await o.keep(hers);
    await o.keep(mine);
    begin(1);
    await vi.waitFor(async () => expect((await o.meta()).map((m) => m.id)).toEqual([hers.id]));
    expect(s.stored).toEqual([mine.id]);
  });

  it("the cookie changing in another tab mid-upload stops everything and sends nothing under the new person", async () => {
    const s = fakeUploads(1);
    s.strict = true;
    let open!: () => void;
    s.gate = new Promise<void>((r) => (open = r));
    const x = shot();
    await o.keep(x);
    const changed = vi.fn();
    begin(1, changed);
    await vi.waitFor(() => expect(s.calls).toContain("session"));
    s.me = 2; // someone else signs in in another tab, after the row was read
    open();
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(s.stored).toEqual([]);
    expect(await rows()).toBe(1);
    // the first person comes back: it carries on
    s.me = 1;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("the cookie changing between the last check and the photo's send leaves the photo on the phone for its owner", async () => {
    const s = fakeUploads(1);
    s.strict = true;
    s.gateAt = "photo"; // the session and group went through as the owner; the photo is about to go
    let open!: () => void;
    s.gate = new Promise<void>((r) => (open = r));
    const x = shot();
    await o.keep(x);
    const changed = vi.fn();
    begin(1, changed);
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    s.me = 2;
    open();
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(s.stored).toEqual([]);
    const [kept] = await o.list(1);
    expect(kept.id).toBe(x.id);
    expect(kept.state).toBe("waiting");
  });

  it("a refused photo stays until the person decides and does not hold up the rest", async () => {
    const s = fakeUploads(1);
    const bad = shot();
    const good = [shot(), shot()];
    await o.keep(bad);
    for (const g of good) await o.keep(g);
    s.failFor.set(bad.id, { status: 413, code: "photo_too_large" }); // the shared session/group calls would otherwise take the one failure, whichever photo got there first
    begin();
    await vi.waitFor(() => expect(s.stored).toEqual(expect.arrayContaining(good.map((g) => g.id))));
    await vi.waitFor(async () => expect((await o.meta()).map((m) => m.state)).toEqual(["refused"]));
    const [left] = await o.meta();
    expect(left.id).toBe(bad.id);
    expect(left.reason).toBe("photo_too_large");
    expect(s.stored).toEqual(good.map((g) => g.id));
  });

  it("one session's problem does not stop another session's photos", async () => {
    const s = fakeUploads(1);
    const stuck = shot({ sessionId: "5e550000-0000-4000-8000-0000000000aa" });
    const fine = shot();
    await o.keep(stuck);
    await o.keep(fine);
    s.failSession.set(stuck.sessionId, { status: 409, code: "homebox_reconnect" });
    begin();
    await vi.waitFor(() => expect(s.stored).toContain(fine.id));
    expect(up.status().blocked).toBe("reconnect");
    expect((await o.meta()).map((m) => m.id)).toEqual([stuck.id]);
  });

  it("no access offers another collection and loses nothing", async () => {
    const s = fakeUploads(1);
    const list = [shot(), shot()];
    for (const x of list) await o.keep(x);
    for (const x of list) s.failFor.set(x.id, { status: 404, code: "not_found" }); // each photo, not whichever request comes first
    begin();
    await vi.waitFor(async () => expect((await o.meta()).every((m) => m.reason === "no_access")).toBe(true));
    expect(await rows()).toBe(2);
    s.failFor.clear(); // the other collection lets them in
    const old = (await o.meta())[0];
    await o.move(list.map((x) => x.id), "5e550000-0000-4000-8000-0000000000bb", "c0000000-0000-4000-8000-000000000002");
    const moved = await o.meta();
    expect(moved.every((m) => m.state === "waiting" && m.sessionId.endsWith("bb") && m.groupId !== old.groupId)).toBe(true);
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect([...s.stored].sort()).toEqual(list.map((x) => x.id).sort()); // two at once: the order between them is not fixed
  });

  it("a photo moved while it was being sent is not deleted from under the move", async () => {
    const x = shot();
    await o.keep(x);
    await o.move([x.id], "5e550000-0000-4000-8000-0000000000cc", x.collectionId);
    expect(await o.confirm(x)).toBe(false);
    expect(await rows()).toBe(1);
  });

  it("retry waits grow to 60 seconds", () => {
    expect([0, 1, 2, 3, 4, 5, 6, 7, 20].map((n) => retryDelay(n) / 1000)).toEqual([1, 2, 4, 8, 16, 32, 60, 60, 60]);
  });

  it("full phone storage: photos still upload (the lease can't be written)", async () => {
    const s = fakeUploads(1);
    const list = [shot(), shot(), shot()];
    for (const x of list) await o.keep(x);
    const put = IDBObjectStore.prototype.put;
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(function (this: IDBObjectStore, ...args) {
      if (this.name === "meta" && (args[0] as { lease?: unknown })?.lease) throw new DOMException("full", "QuotaExceededError");
      return put.apply(this, args);
    });
    begin();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.stored).toHaveLength(3);
  });

  it("a lease made with a clock far ahead holds nothing", async () => {
    const s = fakeUploads(1);
    const x = shot();
    await o.keep(x);
    expect(await o.claim(x.id, "crashed-tab", 30 * 86_400_000)).toBe(true); // a clock set a month ahead
    expect(await o.claim(x.id, "other", 45_000)).toBe(true);
    await o.release("other");
    await o.claim(x.id, "crashed-tab", 30 * 86_400_000);
    const timers = vi.spyOn(globalThis, "setTimeout");
    begin();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.stored).toEqual([x.id]);
    for (const [, ms] of timers.mock.calls) expect(Number(ms ?? 0)).toBeLessThan(2 ** 31 - 1); // never a timer that fires at once
  });

  it("a request that never answers is given up on and tried again", async () => {
    limits.photoBaseMs = 150;
    const s = fakeUploads(1);
    const x = shot();
    s.hang.add(x.id);
    await o.keep(x);
    stop = fast().start(1);
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    s.hang.delete(x.id);
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
    expect(s.stored).toEqual([x.id]);
  });

  it("one photo hung does not stop another from being tried again", async () => {
    const s = fakeUploads(1);
    const [stuck, other] = [shot(), shot()];
    s.hang.add(stuck.id);
    s.failOnce.add(other.id);
    await o.keep(stuck);
    await o.keep(other);
    stop = fast().start(1);
    await vi.waitFor(() => expect(s.stored).toEqual([other.id]), { timeout: 3000 });
    // the server stores a photo before the phone has the receipt and clears its row, so wait for that too
    await vi.waitFor(async () => expect((await o.meta()).map((m) => m.id)).toEqual([stuck.id]), { timeout: 3000 });
  });

  it("says so when the server answers badly, and not that it is sending", async () => {
    const s = fakeUploads(1);
    await o.keep(shot());
    s.failPhoto = { status: 500, code: "error" };
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("retrying"));
    s.failPhoto = null;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(up.status().blocked).toBeNull();
  });

  it("a proxy with nothing behind it reads as no connection, also when asking who is signed in", async () => {
    const s = fakeUploads(1);
    s.meStatus = 502;
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("offline"));
    s.meStatus = null;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it.each([404, 413])("a plain %i from something in the way is retried, not taken as the server's answer", async (status) => {
    const s = fakeUploads(1);
    const x = shot();
    await o.keep(x);
    s.failPhoto = { status, code: "" };
    stop = fast().start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo").length).toBeGreaterThan(0));
    await new Promise((r) => setTimeout(r, 100));
    expect((await o.meta())[0].state).toBe("waiting");
    s.failPhoto = null;
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
  });

  it("a failing server is not hammered: one photo at a time, after one shared wait", async () => {
    const s = fakeUploads(1);
    s.failPhoto = { status: 500, code: "error" };
    for (let i = 0; i < 3; i++) await o.keep(shot());
    stop = createUploader(o, { retry: () => 400 }).start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo")).toHaveLength(2));
    await new Promise((r) => setTimeout(r, 250));
    expect(s.calls.filter((c) => c === "photo")).toHaveLength(2); // the third waits for the shared wait
    s.failPhoto = null;
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
  });

  it("focus while an upload is running does not restart it", async () => {
    const s = fakeUploads(1);
    let open!: () => void;
    s.gate = new Promise<void>((r) => (open = r));
    s.gateAt = "photo";
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    for (let i = 0; i < 4; i++) {
      window.dispatchEvent(new Event("focus"));
      await new Promise((r) => setTimeout(r, 20));
    }
    open();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.calls.filter((c) => c === "photo")).toHaveLength(1);
  });

  it("a long upload keeps its lease", async () => {
    const s = fakeUploads(1);
    let open!: () => void;
    s.gate = new Promise<void>((r) => (open = r));
    s.gateAt = "photo";
    const x = shot();
    await o.keep(x);
    stop = createUploader(o, { leaseMs: 300 }).start(1);
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    await new Promise((r) => setTimeout(r, 500)); // past the first lease
    const [m] = await o.meta();
    expect(m.lease!.until).toBeGreaterThan(Date.now());
    open();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("a wait for photos that are gone stops showing", async () => {
    const s = fakeUploads(1);
    const x = shot();
    await o.keep(x);
    s.fail = [{ status: 409, code: "homebox_reconnect" }];
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("reconnect"));
    await o.remove(x.id);
    await vi.waitFor(() => expect(up.status().blocked).toBeNull());
  });

  it("a photo too big for the time it was given gets more time on each try", async () => {
    limits.photoBaseMs = 100;
    limits.bytesPerS = 1e9;
    const s = fakeUploads(1);
    s.delayPhoto = 150; // slower than the first allowance, quicker than twice it
    const x = shot();
    await o.keep(x);
    stop = fast().start(1);
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 4000 });
    expect(s.calls.filter((c) => c === "photo").length).toBeGreaterThan(1);
  });

  it("a sign-in page on another site reads as signed out, not as no connection", async () => {
    const s = fakeUploads(1);
    s.redirect = true;
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(up.status().blocked).toBe("signed_out"));
    expect(await rows()).toBe(1);
    s.redirect = false;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("a route the server doesn't have (405, or a 404 that isn't ours) is retried, not taken as no access", async () => {
    const s = fakeUploads(1);
    await o.keep(shot());
    s.failPhoto = { status: 405, code: "method_not_allowed" };
    stop = fast().start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo").length).toBeGreaterThan(1));
    expect((await o.meta())[0].state).toBe("waiting");
    s.failPhoto = null;
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
  });

  it("a second check after the receipt: someone else signed in then, so the row stays and nothing is deleted", async () => {
    const s = fakeUploads(1);
    const changed = vi.fn();
    s.afterStored = () => (s.me = 2); // the cookie changes between the send and the delete
    await o.keep(shot());
    begin(1, changed);
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(await rows()).toBe(1);
    s.afterStored = null;
    s.me = 1;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0)); // resent for its owner, same receipt
  });

  it("a second check after the receipt: signed out then, so the row stays", async () => {
    const s = fakeUploads(1);
    s.afterStored = () => (s.me = null);
    await o.keep(shot());
    begin();
    await vi.waitFor(() => expect(s.stored).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 100));
    expect(await rows()).toBe(1);
    s.afterStored = null;
    s.me = 1;
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
  });

  it("while the server fails, one photo is tried per wait, not two", async () => {
    const s = fakeUploads(1);
    s.failPhoto = { status: 500, code: "error" };
    for (let i = 0; i < 4; i++) await o.keep(shot());
    stop = createUploader(o, { retry: () => 200 }).start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo")).toHaveLength(2)); // the first round, two at once
    s.failPhoto = null;
    s.hangAll = true; // later probes hang, so a second one in the same wait would show
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo")).toHaveLength(3));
    await new Promise((r) => setTimeout(r, 150));
    expect(s.calls.filter((c) => c === "photo")).toHaveLength(3);
  });

  it("focus notices that someone else is signed in while a photo is in flight", async () => {
    const s = fakeUploads(1);
    let open!: () => void;
    s.gate = new Promise<void>((r) => (open = r));
    s.gateAt = "photo";
    await o.keep(shot());
    const changed = vi.fn();
    begin(1, changed);
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    s.me = 2;
    window.dispatchEvent(new Event("focus"));
    await vi.waitFor(() => expect(changed).toHaveBeenCalled()); // before the upload has answered
    open();
  });

  it("a lease lost to another tab sends nothing, and is not shown as a server problem", async () => {
    const s = fakeUploads(1);
    const x = shot();
    await o.keep(x);
    const claim = vi.spyOn(o, "claim").mockResolvedValueOnce(false);
    const mine = createUploader(o, { retry: () => 300 });
    stop = mine.start(1);
    await vi.waitFor(() => expect(claim).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 100));
    expect(s.calls).not.toContain("photo");
    expect(mine.status().blocked).toBeNull();
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
  });

  it("a long try is given up when the phone comes back online, and sent again at once", async () => {
    const s = fakeUploads(1);
    const x = shot();
    s.hang.add(x.id);
    await o.keep(x);
    stop = createUploader(o, { staleMs: 50 }).start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo")).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 80));
    s.hang.delete(x.id);
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 2000 });
    expect(s.calls.filter((c) => c === "photo")).toHaveLength(2);
  });

  it("a short try is left alone when the page regains focus", async () => {
    const s = fakeUploads(1);
    const x = shot();
    s.hang.add(x.id);
    await o.keep(x);
    stop = createUploader(o, { staleMs: 5000 }).start(1);
    await vi.waitFor(() => expect(s.calls.filter((c) => c === "photo")).toHaveLength(1));
    window.dispatchEvent(new Event("focus"));
    await new Promise((r) => setTimeout(r, 150));
    expect(s.calls.filter((c) => c === "photo")).toHaveLength(1);
  });

  it("a clock set back while the page is open does not stall the photos", async () => {
    const s = fakeUploads(1);
    s.failPhoto = { status: 500, code: "error" };
    await o.keep(shot());
    stop = createUploader(o, { retry: () => 300 }).start(1);
    await vi.waitFor(() => expect(s.calls).toContain("photo"));
    const real = Date.now.bind(Date);
    vi.spyOn(Date, "now").mockImplementation(() => real() - 3_600_000);
    s.failPhoto = null;
    await vi.waitFor(async () => expect(await rows()).toBe(0), { timeout: 3000 });
  });
});
