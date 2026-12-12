import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import { hooks } from "../api/client.ts";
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
afterEach(() => stop());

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
    s.fail = [{ status: 413, code: "photo_too_large" }];
    begin();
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
    s.fail = [{ status: 409, code: "homebox_reconnect" }];
    begin();
    await vi.waitFor(() => expect(s.stored).toContain(fine.id));
    expect(up.status().blocked).toBe("reconnect");
    expect((await o.meta()).map((m) => m.id)).toEqual([stuck.id]);
  });

  it("no access offers another collection and loses nothing", async () => {
    const s = fakeUploads(1);
    const list = [shot(), shot()];
    for (const x of list) await o.keep(x);
    s.fail = [{ status: 404, code: "not_found" }, { status: 404, code: "not_found" }];
    begin();
    await vi.waitFor(async () => expect((await o.meta()).every((m) => m.reason === "no_access")).toBe(true));
    expect(await rows()).toBe(2);
    const old = (await o.meta())[0];
    await o.move(list.map((x) => x.id), "5e550000-0000-4000-8000-0000000000bb", "c0000000-0000-4000-8000-000000000002");
    const moved = await o.meta();
    expect(moved.every((m) => m.state === "waiting" && m.sessionId.endsWith("bb") && m.groupId !== old.groupId)).toBe(true);
    nudge();
    await vi.waitFor(async () => expect(await rows()).toBe(0));
    expect(s.stored).toEqual(list.map((x) => x.id));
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
});
