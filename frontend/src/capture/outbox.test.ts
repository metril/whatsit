import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IDBFactory, IDBObjectStore } from "fake-indexeddb";
import { createOutbox } from "./outbox.ts";
import { sendShot } from "./send.ts";
import { fakeUploads, shot } from "../test/uploads.ts";

let idb: IDBFactory;
beforeEach(() => {
  idb = new IDBFactory();
});
afterEach(() => vi.restoreAllMocks());
const fresh = () => createOutbox({ idb: () => idb });

describe("outbox", () => {
  it("photos survive a reload", async () => {
    const a = fresh();
    const s = shot();
    expect(await a.keep(s)).toEqual({ where: "phone" });
    a.close();
    const b = fresh(); // a new page on the same database
    const [back] = await b.list(1);
    expect(back.id).toBe(s.id);
    expect(new Uint8Array(back.bytes)).toEqual(new Uint8Array(s.bytes));
  });

  it("keep resolves only after the transaction completes", async () => {
    const o = fresh();
    const put = IDBObjectStore.prototype.put;
    // The request succeeds, then the transaction is aborted before it commits.
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(function (this: IDBObjectStore, ...args) {
      const r = put.apply(this, args);
      r.addEventListener("success", () => queueMicrotask(() => this.transaction.abort()));
      return r;
    });
    const s = fakeUploads(1);
    s.offline = true;
    const kept = await o.keep(shot());
    expect(kept.where).toBe("nowhere");
    await (kept as { rescued: Promise<boolean> }).rescued;
    vi.restoreAllMocks();
    expect(await o.meta()).toEqual([]);
  });

  it("full phone storage: uploads directly", async () => {
    const o = fresh();
    const s = fakeUploads(1);
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const x = shot();
    const kept = await o.keep(x);
    expect(kept).toMatchObject({ where: "nowhere", why: "full" });
    expect(await (kept as { rescued: Promise<boolean> }).rescued).toBe(true);
    expect(s.photos.has(x.id)).toBe(true);
  });

  it("keep never waits for the server: a hung direct upload does not hold the shutter", async () => {
    const o = fresh();
    const s = fakeUploads(1);
    const x = shot();
    s.hang.add(x.id);
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const kept = await Promise.race([o.keep(x), new Promise((r) => setTimeout(() => r("waited"), 500))]);
    expect(kept).toMatchObject({ where: "nowhere", why: "full" });
  });

  it("full storage and no signal: says the photo is not safe", async () => {
    const o = fresh();
    fakeUploads(1).offline = true;
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const kept = await o.keep(shot());
    expect(kept).toMatchObject({ where: "nowhere", why: "full" });
    expect(await (kept as { rescued: Promise<boolean> }).rescued).toBe(false);
  });

  it("works when IndexedDB is missing", async () => {
    const o = createOutbox({ idb: () => undefined });
    const s = fakeUploads(1);
    const x = shot();
    const kept = await o.keep(x);
    expect(kept).toMatchObject({ where: "nowhere", why: "unavailable" });
    expect(await (kept as { rescued: Promise<boolean> }).rescued).toBe(true);
    expect(s.photos.has(x.id)).toBe(true);
    s.offline = true;
    const lost = await o.keep(shot());
    expect(await (lost as { rescued: Promise<boolean> }).rescued).toBe(false);
  });

  it("lists without bytes, and a lease goes to exactly one claimer", async () => {
    const o = fresh();
    const x = shot();
    await o.keep(x);
    expect((await o.meta())[0]).not.toHaveProperty("bytes");
    const wins = await Promise.all([o.claim(x.id, "a", 1000), o.claim(x.id, "b", 1000)]);
    expect(wins.filter(Boolean)).toHaveLength(1);
  });

  it("refusing, moving and trying again never rewrite a photo's bytes", async () => {
    const o = fresh();
    const x = shot();
    await o.keep(x);
    const put = IDBObjectStore.prototype.put;
    const wrote: string[] = [];
    vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(function (this: IDBObjectStore, ...args) {
      wrote.push(this.name);
      return put.apply(this, args);
    });
    await o.refuse([x.id], "photo_too_large");
    expect((await o.take(x.id))?.state).toBe("refused");
    expect((await o.list(1))[0].reason).toBe("photo_too_large");
    await o.retry([x.id]);
    expect((await o.take(x.id))?.state).toBe("waiting");
    await o.refuse([x.id], "no_access");
    await o.move([x.id], "5e550000-0000-4000-8000-0000000000dd", "c0000000-0000-4000-8000-000000000002");
    const back = await o.take(x.id);
    expect(back).toMatchObject({ state: "waiting", sessionId: "5e550000-0000-4000-8000-0000000000dd", collectionId: "c0000000-0000-4000-8000-000000000002" });
    expect(back!.reason).toBeUndefined();
    expect(new Uint8Array(back!.bytes)).toEqual(new Uint8Array(x.bytes));
    expect(wrote.length).toBeGreaterThan(0);
    expect(wrote).not.toContain("shots");
  });

  it("retake keeps replaces across reload", async () => {
    const a = fresh();
    const x = shot({ replaces: "00000000-0000-4000-8000-0000000000aa" });
    await a.keep(x);
    a.close();
    const b = fresh();
    expect((await b.meta())[0].replaces).toBe(x.replaces);
    expect((await b.take(x.id))?.replaces).toBe(x.replaces);
    await b.refuse([x.id], "photo_conflict"); // a refusal and a retry rewrite only the small row
    await b.retry([x.id]);
    expect((await b.take(x.id))?.replaces).toBe(x.replaces);
  });

  it("old photo stays until the new one is confirmed", async () => {
    const o = fresh();
    const s = fakeUploads(1);
    const x = shot({ replaces: "00000000-0000-4000-8000-0000000000aa" });
    s.failOnce.add(x.id);
    await o.keep(x);
    expect(await sendShot(x)).toMatchObject({ ok: false, kind: "retry" });
    expect(s.replaced.size).toBe(0); // nothing asked the server to drop the old one yet
    expect(s.queries[0]).toContain(`replaces=${x.replaces}`); // the failed try named it too: the server drops it only on success
    expect(await o.take(x.id)).toBeDefined(); // the new photo is still on the phone
    expect(await sendShot(x)).toEqual({ ok: true });
    expect(s.replaced.get(x.id)).toBe(x.replaces);
  });

  it("a refused replaces is sent again as a new photo of the same item", async () => {
    const s = fakeUploads(1);
    s.badReplaces = true;
    const x = shot({ replaces: "00000000-0000-4000-8000-0000000000aa" });
    expect(await sendShot(x)).toEqual({ ok: true });
    expect(s.stored).toEqual([x.id]);
    expect(s.replaced.size).toBe(0);
    expect(s.queries).toHaveLength(2);
    expect(s.queries[1]).not.toContain("replaces");
    expect(s.queries[1]).toContain(`group=${x.groupId}`);
  });
});
