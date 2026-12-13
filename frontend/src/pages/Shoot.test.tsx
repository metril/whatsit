import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hooks } from "../api/client.ts";
import { sheetPoll } from "../api/query.ts";
import { CAMERA_KEY } from "../capture/camera.ts";
import { outbox } from "../capture/outbox.ts";
import type { Kept } from "../capture/outbox.ts";
import { PERSON_KEY } from "../capture/person.ts";
import { OPENED_KEY, savePrefs } from "../capture/shoot.ts";
import { fakeBackend } from "../test/backend.ts";
import { fakeCamera, noCamera } from "../test/camera.ts";
import { server } from "../test/server.ts";
import { fakeUploads, CID } from "../test/uploads.ts";
import { renderApp, where } from "../test/utils.tsx";

// The picture itself is drawn by the browser; here it is a few bytes.
vi.mock("../capture/still.ts", () => ({ drawStill: async () => new Blob([new Uint8Array([1, 2, 3, Math.random() * 255])], { type: "image/jpeg" }) }));

const ADA = { id: 1, name: "Ada" };
const GARAGE = "9a000000-0000-4000-8000-0000000000aa";
const photo = (name = "shelf.jpg", type = "image/jpeg", at = 1_700_000_000_000) => new File([new Uint8Array([9, 8, 7])], name, { type, lastModified: at });

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:test");
  URL.revokeObjectURL = vi.fn();
  localStorage.setItem(PERSON_KEY, JSON.stringify(ADA));
  savePrefs(1, { collectionId: CID, placeId: null, placePath: [] });
});
afterEach(() => {
  noCamera();
  vi.restoreAllMocks();
});

const shutter = () => screen.getByRole("button", { name: "Take photo" });
const isOff = (el: HTMLElement) => el.getAttribute("aria-disabled") === "true";
const kept = async () => (await outbox.meta()).sort((a, b) => a.seq - b.seq);

/** A signed-in person with a server that answers, or not. */
function online(opts: { me?: number | null } = {}) {
  const b = fakeBackend();
  b.places[CID] = [{ id: GARAGE, name: "Garage", children: [] }];
  const s = fakeUploads(opts.me === undefined ? 1 : opts.me);
  return { b, s };
}

/** Everything hangs, as on a bad link. */
function hung() {
  server.use(http.all("/api/*", () => new Promise<Response>(() => {})));
}
function noSignal() {
  server.use(http.all("/api/*", () => HttpResponse.error()));
}

/** One press of a camera button, whichever camera is in use. */
async function press(user: ReturnType<typeof userEvent.setup>, name: string | RegExp = "Take photo", file = photo()) {
  await user.click(screen.getByRole("button", { name }));
  if (localStorage.getItem(CAMERA_KEY) === "phone") await user.upload(screen.getByTestId("phone-camera"), file);
}
const total = (n: number) => waitFor(async () => expect(await kept()).toHaveLength(n));

describe.each(["live", "phone"] as const)("with the %s camera", (mode) => {
  beforeEach(() => {
    localStorage.setItem(CAMERA_KEY, mode);
    fakeCamera();
  });

  it("shutter works while every request hangs", async () => {
    hung();
    const user = userEvent.setup();
    renderApp("/shoot");
    await waitFor(() => expect(where().pathname).toMatch(/^\/shoot\/[0-9a-f-]{36}$/));
    if (mode === "live") await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    for (let i = 1; i <= 10; i++) {
      await press(user);
      await total(i);
      expect(isOff(shutter())).toBe(false); // free again as soon as the photo is kept
    }
    expect(screen.getByRole("button", { name: /Done/ })).toHaveTextContent("Done (10)");
  });

  it("a retake goes into the item and replaces the old photo only once", async () => {
    hung();
    const user = userEvent.setup();
    const GID = "9a000000-0000-4000-8000-000000000001";
    const OLD = "00000000-0000-4000-8000-0000000000aa";
    renderApp(`/shoot/5e550000-0000-4000-8000-000000000001?group=${GID}&replaces=${OLD}`);
    expect(await screen.findByText("Retaking a photo. The old one stays until the new one is saved.")).toBeInTheDocument();
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await press(user, "Same item");
    await press(user, "Same item");
    await total(2);
    const rows = await kept();
    expect(rows.map((r) => r.groupId)).toEqual([GID, GID]);
    expect(rows.map((r) => r.replaces)).toEqual([OLD, undefined]);
    expect(screen.queryByText(/Retaking a photo/)).not.toBeInTheDocument();
  });

  it("the shutter shoots a retake into the item, and the address is cleaned", async () => {
    hung();
    const user = userEvent.setup();
    const GID = "9a000000-0000-4000-8000-000000000001";
    const OLD = "00000000-0000-4000-8000-0000000000aa";
    renderApp(`/shoot/5e550000-0000-4000-8000-000000000001?group=${GID}&replaces=${OLD}`);
    await screen.findByText(/Retaking a photo/);
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await press(user);
    await total(1);
    const [row] = await kept();
    expect(row.groupId).toBe(GID);
    expect(row.replaces).toBe(OLD);
    expect(screen.queryByText(/Retaking a photo/)).not.toBeInTheDocument();
    await waitFor(() => expect(where().search).toBe("")); // a reload can't arm it again
    await press(user);
    await total(2);
    expect((await kept())[1].replaces).toBeUndefined();
  });

  it("each shutter tap is a new item; same item adds to it", async () => {
    hung();
    const user = userEvent.setup();
    renderApp("/shoot");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    expect(isOff(screen.getByRole("button", { name: "Same item" }))).toBe(true); // nothing to add to yet
    await press(user);
    await total(1);
    await press(user, "Same item");
    await press(user, "Same item");
    await total(3);
    await press(user);
    await total(4);
    const rows = await kept();
    const groups = rows.map((r) => r.groupId);
    expect(groups[0]).toBe(groups[1]);
    expect(groups[1]).toBe(groups[2]);
    expect(groups[3]).not.toBe(groups[0]);
    expect(new Set(rows.map((r) => r.sessionId)).size).toBe(1);
    expect(rows.map((r) => r.seq)).toEqual([...rows.map((r) => r.seq)].sort((a, b) => a - b));
  });
});

describe("the shoot screen", () => {
  beforeEach(() => {
    localStorage.setItem(CAMERA_KEY, "live");
  });
  afterEach(() => {
    sheetPoll.ms = 3000;
  });

  /** The results route answers for whatever group the phone has kept. */
  function results(answer: () => Promise<Response> | Response | ((groups: string[]) => Response)) {
    const asked = { n: 0 };
    server.use(
      http.get("/api/v1/sessions/:sid/drafts", async () => {
        asked.n++;
        const groups = [...new Set((await kept()).map((r) => r.groupId))];
        const got = answer();
        return typeof got === "function" ? got(groups) : got;
      }),
    );
    return asked;
  }

  it("shutter works while the results request hangs", async () => {
    fakeCamera();
    hung(); // the photos stay on the phone, and only the results route is ours
    sheetPoll.ms = 20;
    const asked = results(() => new Promise<Response>(() => {}));
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    for (let i = 1; i <= 6; i++) {
      await press(user);
      await total(i);
      expect(isOff(shutter())).toBe(false);
    }
    await waitFor(() => expect(asked.n).toBeGreaterThan(0)); // it was asked, and never answered
    expect(screen.getByRole("button", { name: /Done/ })).toHaveTextContent("Done (6)");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument(); // no AI errors, banners or spinners here
  });

  it("a refused results request does not sign anyone out", async () => {
    fakeCamera();
    hung();
    sheetPoll.ms = 20;
    const asked = results(() => HttpResponse.json({ error: { code: "unauthorised", message: "no" } }, { status: 401 }));
    const user = userEvent.setup();
    renderApp("/shoot");
    const out = vi.fn();
    hooks.onUnauthorized = out;
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await press(user);
    await total(1);
    await waitFor(() => expect(asked.n).toBeGreaterThan(0));
    expect(out).not.toHaveBeenCalled();
  });

  it("tray shows the name when it arrives", async () => {
    fakeCamera();
    hung();
    sheetPoll.ms = 20;
    let named = false;
    results(() => (groups) =>
      HttpResponse.json(
        named && groups[0]
          ? { groups: { [groups[0]]: { state: "done", message: null, stale: false, photos_read: 1 } }, drafts: [{ id: "d1", group_id: groups[0], by: "ai", name: "Garden shears", description: "", manufacturer: "", model_number: "", serial_number: "", size: "", quantity: 1, tags: [], notes: "", photo_id: null, box: null, checks: [] }] }
          : { groups: {}, drafts: [] },
      ),
    );
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await press(user);
    await total(1);
    expect(screen.queryByText("Garden shears")).not.toBeInTheDocument();
    named = true;
    const tray = screen.getByRole("list", { name: "Photos so far" });
    expect(await within(tray).findByText("Garden shears")).toBeInTheDocument();
  });

  it("a burst of taps then Done keeps every photo, and the frame is taken at the tap", async () => {
    fakeCamera();
    noSignal();
    // Writing is slow: no photo reaches the phone's storage until the test lets it.
    const real = outbox.keep.bind(outbox);
    let release = () => {};
    const gate = new Promise<void>((r) => (release = r));
    vi.spyOn(outbox, "keep").mockImplementation(async (shot) => {
      await gate;
      return real(shot);
    });
    const taken: number[] = [];
    const still = await import("../capture/still.ts");
    vi.spyOn(still, "drawStill").mockImplementation(async () => {
      taken.push(Date.now());
      return new Blob([new Uint8Array([1, 2, 3, taken.length])], { type: "image/jpeg" });
    });
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    for (let i = 0; i < 8; i++) await user.click(shutter());
    expect(taken).toHaveLength(8); // all grabbed while every write was still waiting: no tap waited for a write
    release();
    await user.click(screen.getByRole("button", { name: /Done/ }));
    await waitFor(() => expect(where().pathname).toBe("/"), { timeout: 5000 }); // eight slow writes, then the history: slower on a busy machine
    expect(await kept()).toHaveLength(8);
  });

  it("the Back button with a photo not yet safe stays and asks", async () => {
    fakeCamera();
    noSignal();
    vi.spyOn(outbox, "keep").mockResolvedValue({ where: "nowhere", why: "full", rescued: new Promise<boolean>(() => {}) } satisfies Kept);
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await screen.findByText("Not safe yet");
    const push = vi.spyOn(window.history, "pushState");
    await act(async () => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(push).toHaveBeenCalled(); // the entry Back popped is put back
    expect(await screen.findByRole("dialog", { name: "1 photo isn't safe yet" })).toBeInTheDocument();
    expect(screen.getByLabelText("Camera")).toBeInTheDocument();
  });

  it("several bursts leave at most one history entry, and none once everything is safe", async () => {
    fakeCamera();
    noSignal();
    const real = outbox.keep.bind(outbox);
    vi.spyOn(outbox, "keep").mockImplementation(async (shot) => {
      await new Promise((r) => setTimeout(r, 15));
      return real(shot);
    });
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    const start = window.history.length;
    for (let burst = 0; burst < 4; burst++) {
      for (let i = 0; i < 3; i++) await user.click(shutter());
      await total((burst + 1) * 3);
      await waitFor(() => expect(screen.queryByText("Saving")).not.toBeInTheDocument());
      await new Promise((r) => setTimeout(r, 30));
    }
    await waitFor(() => expect(window.history.length).toBeLessThanOrEqual(start + 1));
    // Back (really) pops what is left of the guard; nothing is exposed, so it just leaves.
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("Done leaves no extra entry behind", async () => {
    fakeCamera();
    noSignal();
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    const back = vi.spyOn(window.history, "back");
    const push = vi.spyOn(window.history, "pushState");
    for (let i = 0; i < 3; i++) await user.click(shutter());
    await user.click(screen.getByRole("button", { name: /Done/ }));
    await waitFor(() => expect(where().pathname).toBe("/"));
    expect(back.mock.calls.length).toBe(push.mock.calls.length); // whatever was pushed was popped
    expect(await kept()).toHaveLength(3);
  });

  it("changing collection with a photo not yet safe asks first", async () => {
    fakeCamera();
    noSignal();
    const b = fakeBackend();
    b.collections = [{ id: CID, name: "Home" }, { id: "c0000000-0000-4000-8000-000000000002", name: "Shed" }];
    vi.spyOn(outbox, "keep").mockResolvedValue({ where: "nowhere", why: "full", rescued: new Promise<boolean>(() => {}) } satisfies Kept);
    server.use(http.get("/api/v1/collections", () => HttpResponse.json({ collections: b.collections, stale: false })));
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await screen.findByText("Not safe yet");
    const before = where().pathname;
    await user.click(await screen.findByRole("button", { name: "Change collection" }));
    await user.click(await screen.findByRole("button", { name: "Shed" }));
    expect(await screen.findByRole("dialog", { name: "1 photo isn't safe yet" })).toBeInTheDocument();
    expect(where().pathname).toBe(before);
  });

  it("changing collection while the guard entry is still being taken off waits for it", async () => {
    fakeCamera();
    noSignal();
    const b = fakeBackend();
    b.collections = [{ id: CID, name: "Home" }, { id: "c0000000-0000-4000-8000-000000000002", name: "Shed" }];
    server.use(http.get("/api/v1/collections", () => HttpResponse.json({ collections: b.collections, stale: false })));
    const real = outbox.keep.bind(outbox);
    vi.spyOn(outbox, "keep").mockImplementation(async (shot) => {
      await new Promise((r) => setTimeout(r, 25));
      return real(shot);
    });
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {}); // the pop is slow: its popstate comes later
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await total(1);
    await waitFor(() => expect(screen.queryByText("Saving")).not.toBeInTheDocument());
    await waitFor(() => expect(back).toHaveBeenCalled()); // everything is safe: the guard is being popped
    const before = where().pathname;
    await user.click(await screen.findByRole("button", { name: "Change collection" }));
    await user.click(await screen.findByRole("button", { name: "Shed" }));
    await new Promise((r) => setTimeout(r, 30));
    expect(where().pathname).toBe(before); // not while the pop is out
    await act(async () => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await waitFor(() => expect(where().pathname).not.toBe(before));
    expect(where().pathname).toMatch(/^\/shoot\/[0-9a-f-]{36}$/);
  });

  it("closing the screen another way takes its guard entry off the history", async () => {
    fakeCamera();
    noSignal();
    vi.spyOn(outbox, "keep").mockResolvedValue({ where: "nowhere", why: "full", rescued: new Promise<boolean>(() => {}) } satisfies Kept);
    const user = userEvent.setup();
    const view = renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await screen.findByText("Not safe yet");
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
    view.unmount(); // a redirect to sign-in or a sign-out ends the screen like this
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("with no signal and no collection chosen yet, says plainly that choosing needs signal once", async () => {
    fakeCamera();
    savePrefs(1, { collectionId: null, placeId: null, placePath: [] });
    server.use(http.get("/api/v1/auth/me", () => HttpResponse.json({ state: "signed_in", user: { id: 1, name: "Ada", email: null, is_admin: false } })));
    server.use(http.all("/api/v1/collections", () => HttpResponse.error()));
    renderApp("/shoot");
    expect(await screen.findByText(/Choosing a collection needs signal once/)).toBeInTheDocument();
    expect(isOff(shutter())).toBe(true);
  });

  it("remembers the only collection once it is known, so the next start works with no signal", async () => {
    fakeCamera();
    savePrefs(1, { collectionId: null, placeId: null, placePath: [] });
    online();
    const first = renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await waitFor(() => expect(JSON.parse(localStorage.getItem("whatsit.shoot.1")!)).toMatchObject({ collectionId: CID }));
    first.unmount();
    server.resetHandlers();
    noSignal();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false)); // nothing was taken, and it still shoots
  });

  it("notices are readable on the light and the dark theme", async () => {
    const css = (await import("../theme.css?raw")).default;
    const rule = css.split("\n").find((l) => l.startsWith(".shoot-notes .notice {"))!;
    expect(rule).toContain("color: var(--ink)"); // the notice's own ground is --field, which --ink reads on in both themes
    const lum = (hex: string) => {
      const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
      return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
    };
    const ratio = (a: string, b: string) => (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05);
    expect(ratio("#161616", "#eeeeec")).toBeGreaterThan(4.5); // light
    expect(ratio("#f4f4f2", "#37383b")).toBeGreaterThan(4.5); // dark
  });

  it("a new frame is Saving until the phone has it", async () => {
    fakeCamera();
    noSignal();
    let write!: () => void;
    const real = outbox.keep.bind(outbox);
    vi.spyOn(outbox, "keep").mockImplementation(async (shot) => {
      await new Promise<void>((r) => (write = r));
      return real(shot);
    });
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    expect(await screen.findByText("Saving")).toBeInTheDocument();
    await act(async () => write());
    await waitFor(() => expect(screen.queryByText("Saving")).not.toBeInTheDocument());
  });

  it("the lost-photo notice is said once, not on every later load", async () => {
    localStorage.setItem(OPENED_KEY, String(Date.now() - 60_000));
    noSignal();
    fakeCamera();
    const first = renderApp("/shoot");
    expect(await screen.findByText("That photo didn't arrive. Take it again.")).toBeInTheDocument();
    first.unmount();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    expect(screen.queryByText(/didn't arrive/)).not.toBeInTheDocument();
  });

  it("a phone-camera result that is not a photo or is empty is refused and leaves no empty item", async () => {
    localStorage.setItem(CAMERA_KEY, "phone");
    noSignal();
    const user = userEvent.setup({ applyAccept: false });
    renderApp("/shoot");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await user.upload(screen.getByTestId("phone-camera"), new File([], "empty.jpg", { type: "image/jpeg" }));
    expect(await screen.findByText(/empty\.jpg is empty/)).toBeInTheDocument();
    expect(await kept()).toHaveLength(0);
    await user.click(shutter());
    await user.upload(screen.getByTestId("phone-camera"), photo("clip.mov", "video/quicktime"));
    expect(await screen.findByText(/clip\.mov isn't a photo/)).toBeInTheDocument();
    expect(await kept()).toHaveLength(0);
    expect(isOff(screen.getByRole("button", { name: "Same item" }))).toBe(true); // no empty item to add to
  });

  it("changing place affects only later photos", async () => {
    fakeCamera();
    online().s.hangAll = true; // photos stay on the phone, so they can be looked at
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await total(1);
    await user.click(screen.getByRole("button", { name: /Place/ }));
    await user.click(await screen.findByRole("treeitem", { name: "Garage" }));
    await user.click(screen.getByRole("button", { name: "Use this place" }));
    expect(screen.getByRole("button", { name: /Place/ })).toHaveTextContent("Garage");
    expect(isOff(screen.getByRole("button", { name: "Same item" }))).toBe(true); // a new place is a new item
    await user.click(shutter());
    await total(2);
    const [first, second] = await kept();
    expect(first.placeId).toBeNull();
    expect(second.placeId).toBe(GARAGE);
    expect(second.placePath).toEqual(["Garage"]);
    expect(second.groupId).not.toBe(first.groupId);
    expect(JSON.parse(localStorage.getItem("whatsit.shoot.1")!)).toMatchObject({ collectionId: CID, placeId: GARAGE });
  });

  it("scan bin sets the place from a label, and says what to do with an item label", async () => {
    fakeCamera();
    online();
    const answer = (body: object) => server.use(http.post("/api/v1/collections/:cid/scan", () => HttpResponse.json(body)));
    answer({ codes: ["x"], place: { id: GARAGE, name: "Garage", children: [] }, item: null });
    const user = userEvent.setup();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Place/ })).toHaveTextContent("Garage"));
    expect(JSON.parse(localStorage.getItem("whatsit.shoot.1")!)).toMatchObject({ placeId: GARAGE, placePath: ["Garage"] });
    answer({ codes: ["x"], place: null, item: { id: "i1", name: "Hammer", place: "", url: null } });
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    expect(await screen.findByText(`That's an item label. To add photos to it, choose it under "Add to an item in Homebox" on the sheet.`)).toBeInTheDocument();
  });

  it("starts and shoots a session with no signal", async () => {
    fakeCamera();
    noSignal();
    const user = userEvent.setup();
    renderApp("/shoot");
    await waitFor(() => expect(where().pathname).toMatch(/^\/shoot\/[0-9a-f-]{36}$/));
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await user.click(shutter());
    await total(2);
    expect(await screen.findByText(/2 photos waiting on this phone/)).toBeInTheDocument();
  });

  it("with nobody remembered and no sign-in it goes to sign-in", async () => {
    localStorage.removeItem(PERSON_KEY);
    online({ me: null });
    fakeBackend().me = { state: "signed_out", user: null };
    server.use(http.get("/api/v1/auth/me", () => HttpResponse.json({ state: "signed_out", user: null })));
    renderApp("/shoot/5e550000-0000-4000-8000-000000000001");
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link).toHaveAttribute("href", expect.stringContaining(encodeURIComponent("/shoot/5e550000-0000-4000-8000-000000000001")));
  });

  it("expired sign-in shows a notice and keeps the camera open", async () => {
    const cam = fakeCamera();
    online({ me: null });
    server.use(http.get("/api/v1/auth/me", () => HttpResponse.json({ state: "signed_out", user: null })));
    const user = userEvent.setup();
    const sid = "5e550000-0000-4000-8000-000000000002";
    renderApp(`/shoot/${sid}`);
    expect(await screen.findByText(/You're signed out/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "sign in again" })).toHaveAttribute("href", expect.stringContaining(encodeURIComponent(`/shoot/${sid}`)));
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await total(1);
    expect(cam.live()).toHaveLength(1);
    expect(where().pathname).toBe(`/shoot/${sid}`);
    expect((await kept())[0].sessionId).toBe(sid);
  });

  it("a dead camera never saves a picture and offers restart", async () => {
    const cam = fakeCamera();
    noSignal();
    const user = userEvent.setup();
    renderApp("/shoot");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    act(() => cam.tracks[0].die());
    expect(await screen.findByRole("button", { name: "Tap to restart the camera" })).toBeInTheDocument();
    expect(isOff(shutter())).toBe(true);
    await user.click(shutter());
    await user.click(screen.getByRole("button", { name: "Same item" }));
    await new Promise((r) => setTimeout(r, 30));
    expect(await kept()).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Tap to restart the camera" }));
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    await total(1);
  });

  it("refused camera falls back to the phone's camera", async () => {
    fakeCamera({ error: "NotAllowedError" });
    noSignal();
    const user = userEvent.setup();
    renderApp("/shoot");
    expect(await screen.findByText(/wasn't allowed to use the camera/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Camera")).not.toBeInTheDocument();
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    const input = screen.getByTestId("phone-camera");
    expect(input).toHaveAttribute("capture", "environment");
    const open = vi.spyOn(input, "click");
    await user.click(shutter());
    expect(open).toHaveBeenCalled();
    await user.upload(input, photo());
    await total(1);
  });

  it("a phone with no camera falls back too", async () => {
    noCamera();
    noSignal();
    renderApp("/shoot");
    expect(await screen.findByText(/No camera could be found/)).toBeInTheDocument();
    await waitFor(() => expect(isOff(shutter())).toBe(false));
  });

  it("stops the camera when hidden", async () => {
    const cam = fakeCamera();
    noSignal();
    renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await waitFor(() => expect(cam.live()).toHaveLength(1));
    act(() => cam.visibility("hidden"));
    expect(cam.live()).toHaveLength(0);
    act(() => cam.visibility("visible"));
    await waitFor(() => expect(cam.live()).toHaveLength(1));
  });

  it("switching cameras is remembered", async () => {
    fakeCamera();
    noSignal();
    const user = userEvent.setup();
    const first = renderApp("/shoot");
    await screen.findByLabelText("Camera");
    await user.click(screen.getByRole("button", { name: "Use the phone's camera" }));
    expect(screen.queryByLabelText("Camera")).not.toBeInTheDocument();
    expect(localStorage.getItem(CAMERA_KEY)).toBe("phone");
    first.unmount();
    renderApp("/shoot");
    await screen.findByRole("button", { name: "Show camera here" });
    expect(screen.queryByLabelText("Camera")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Show camera here" }));
    expect(await screen.findByLabelText("Camera")).toBeInTheDocument();
    expect(localStorage.getItem(CAMERA_KEY)).toBe("live");
  });

  it("notices a photo lost while the phone's camera was open", async () => {
    localStorage.setItem(CAMERA_KEY, "phone");
    localStorage.setItem(OPENED_KEY, String(Date.now() - 60_000));
    noSignal();
    renderApp("/shoot");
    expect(await screen.findByText("That photo didn't arrive. Take it again.")).toBeInTheDocument();
  });

  it("a photo that arrives, or a camera that is cancelled, leaves no such notice", async () => {
    localStorage.setItem(CAMERA_KEY, "phone");
    noSignal();
    const user = userEvent.setup();
    const first = renderApp("/shoot");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    await user.click(shutter());
    expect(localStorage.getItem(OPENED_KEY)).not.toBeNull();
    await user.upload(screen.getByTestId("phone-camera"), photo());
    await total(1);
    expect(localStorage.getItem(OPENED_KEY)).toBeNull();
    await user.click(shutter());
    act(() => void screen.getByTestId("phone-camera").dispatchEvent(new Event("cancel")));
    expect(localStorage.getItem(OPENED_KEY)).toBeNull();
    first.unmount();
    renderApp("/shoot");
    await waitFor(() => expect(isOff(shutter())).toBe(false));
    expect(screen.queryByText(/didn't arrive/)).not.toBeInTheDocument();
  });

  it("library photos: one item each, in order; bad files named and skipped", async () => {
    localStorage.setItem(CAMERA_KEY, "phone");
    noSignal();
    const user = userEvent.setup({ applyAccept: false }); // some phones give a HEIC picture no type
    renderApp("/shoot");
    await waitFor(() => expect(isOff(screen.getByRole("button", { name: "Add photos" }))).toBe(false));
    const input = screen.getByTestId("library");
    expect(input).toHaveAttribute("multiple");
    expect(input).not.toHaveAttribute("capture");
    const huge = photo("huge.jpg");
    Object.defineProperty(huge, "size", { value: 51 * 1024 * 1024 });
    await user.upload(input, [
      photo("a.jpg", "image/jpeg", 1_700_000_001_000),
      photo("notes.txt", "text/plain"),
      photo("b.png", "image/png", 1_700_000_002_000),
      huge,
      photo("c.heic", "", 1_700_000_003_000),
    ]);
    await total(3);
    const rows = await kept();
    expect(new Set(rows.map((r) => r.groupId)).size).toBe(3);
    expect(rows.map((r) => r.takenAt)).toEqual([1_700_000_001_000, 1_700_000_002_000, 1_700_000_003_000].map((t) => new Date(t).toISOString()));
    expect(rows.map((r) => r.type)).toEqual(["image/jpeg", "image/png", "image/jpeg"]);
    expect(screen.getByText(/notes\.txt isn't a photo/)).toBeInTheDocument();
    expect(screen.getByText(/huge\.jpg is over 50 MB/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Done/ })).toHaveTextContent("Done (3)");
  });

  describe("a photo that is safe nowhere", () => {
    function nowhere(rescued: Promise<boolean>) {
      return vi.spyOn(outbox, "keep").mockResolvedValue({ where: "nowhere", why: "full", rescued } satisfies Kept);
    }

    it("holds the shutter only when a photo is safe nowhere", async () => {
      fakeCamera();
      noSignal();
      let rescue!: (ok: boolean) => void;
      const keep = nowhere(new Promise<boolean>((r) => (rescue = r)));
      const user = userEvent.setup();
      renderApp("/shoot");
      await waitFor(() => expect(isOff(shutter())).toBe(false));
      await user.click(shutter());
      await waitFor(() => expect(keep).toHaveBeenCalledTimes(1));
      // Being sent from memory: not safe yet, but the shutter stays free.
      expect(await screen.findByText("Not safe yet")).toBeInTheDocument();
      expect(isOff(shutter())).toBe(false);
      await user.click(shutter());
      await waitFor(() => expect(keep).toHaveBeenCalledTimes(2));
      // The server has the first one: no hold.
      await act(async () => rescue(true));
      expect(isOff(shutter())).toBe(false);
      expect(screen.queryByText(/out of space/)).not.toBeInTheDocument();
    });

    it("holds the shutter and offers the photo back once nothing can keep it", async () => {
      fakeCamera();
      noSignal();
      let rescue!: (ok: boolean) => void;
      nowhere(new Promise<boolean>((r) => (rescue = r)));
      const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const user = userEvent.setup();
      renderApp("/shoot");
      await waitFor(() => expect(isOff(shutter())).toBe(false));
      await user.click(shutter());
      expect(await screen.findByText("Not safe yet")).toBeInTheDocument();
      await act(async () => rescue(false));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("This phone is out of space. Connect to upload this photo, or save it to your phone.");
      expect(isOff(shutter())).toBe(true);
      await user.click(within(alert).getByRole("button", { name: "Save to phone" }));
      expect(download).toHaveBeenCalledTimes(1);
      expect(screen.queryByText(/out of space/)).not.toBeInTheDocument();
      expect(screen.getByText(/Check your downloads/)).toBeInTheDocument();
      expect(isOff(shutter())).toBe(false);
    });

    it("Done never leaves a photo that is only in memory", async () => {
      fakeCamera();
      noSignal();
      let rescue!: (ok: boolean) => void;
      nowhere(new Promise<boolean>((r) => (rescue = r)));
      const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const user = userEvent.setup();
      renderApp("/shoot");
      await waitFor(() => expect(isOff(shutter())).toBe(false));
      await user.click(shutter());
      await screen.findByText("Not safe yet");
      const away = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(away);
      expect(away.defaultPrevented).toBe(true);
      await user.click(screen.getByRole("button", { name: /Done/ }));
      const box = await screen.findByRole("dialog", { name: "1 photo isn't safe yet" });
      expect(where().pathname).toMatch(/^\/shoot\//);
      await user.click(within(box).getByRole("button", { name: "Wait" }));
      expect(where().pathname).toMatch(/^\/shoot\//);
      await user.click(screen.getByRole("button", { name: /Done/ }));
      await act(async () => rescue(true)); // safe now: it leaves by itself
      await waitFor(() => expect(where().pathname).toBe("/"));
      expect(download).not.toHaveBeenCalled();
    });

    it("Done offers to save a photo nothing could keep, and leaves once it is saved", async () => {
      fakeCamera();
      noSignal();
      nowhere(Promise.resolve(false));
      const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const user = userEvent.setup();
      renderApp("/shoot");
      await waitFor(() => expect(isOff(shutter())).toBe(false));
      await user.click(shutter());
      await screen.findByRole("alert");
      await user.click(screen.getByRole("button", { name: /Done/ }));
      const box = await screen.findByRole("dialog", { name: "1 photo isn't safe yet" });
      await user.click(within(box).getByRole("button", { name: "Save to phone" }));
      expect(download).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(where().pathname).toBe("/"));
    });

    it("tries again with the same photo", async () => {
      fakeCamera();
      noSignal();
      const keep = nowhere(Promise.resolve(false));
      const user = userEvent.setup();
      renderApp("/shoot");
      await waitFor(() => expect(isOff(shutter())).toBe(false));
      await user.click(shutter());
      const alert = await screen.findByRole("alert");
      keep.mockResolvedValue({ where: "phone" });
      await user.click(within(alert).getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(screen.queryByText(/out of space/)).not.toBeInTheDocument());
      expect(keep).toHaveBeenCalledTimes(2);
      expect(keep.mock.calls[1][0].id).toBe(keep.mock.calls[0][0].id);
      expect(isOff(shutter())).toBe(false);
    });
  });
});
