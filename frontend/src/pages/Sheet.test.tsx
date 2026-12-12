import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sheetPoll, undoWindow } from "../api/query.ts";
import { PERSON_KEY } from "../capture/person.ts";
import { loadPrefs, savePrefs } from "../capture/shoot.ts";
import { BEING_MADE, CANT_SHOW } from "../components/Frame.tsx";
import { fakeBackend } from "../test/backend.ts";
import { fakeSessions, group, SID } from "../test/sessions.ts";
import { CID } from "../test/uploads.ts";
import { renderApp, where } from "../test/utils.tsx";

const GARAGE = "9a000000-0000-4000-8000-0000000000aa";

beforeEach(() => {
  sheetPoll.ms = 3_600_000; // only the tests that want polling turn it on
  undoWindow.ms = 10_000;
  fakeBackend().places[CID] = [{ id: GARAGE, name: "Garage", children: [] }];
});
afterEach(() => {
  sheetPoll.ms = 3000;
  undoWindow.ms = 10_000;
  vi.useRealTimers();
});

const frames = () => screen.getAllByRole("button", { name: /^Item \d/ });
const open = () => renderApp(`/sessions/${SID}`);

describe("the contact sheet", () => {
  it("frames are in shooting order, with the place underneath and +2 for extra photos", async () => {
    fakeSessions([group(1, [1], ["Garage", "Shelf A"]), group(2, [2, 3, 4], ["Shed"]), group(3, [5])]);
    open();
    await screen.findByRole("list", { name: /in the order they were shot/ });
    const list = frames();
    expect(list.map((f) => f.getAttribute("aria-label"))).toEqual(["Item 1, Garage › Shelf A", "Item 2 +2, Shed, 3 photos", "Item 3, No place yet"]);
    expect(list.map((f) => f.getAttribute("data-frame"))).toEqual(["1", "2", "3"]);
    expect(within(list[1]).getByText("+2")).toBeInTheDocument();
    expect(screen.getByText("Garage › Shelf A")).toBeInTheDocument(); // the place sits underneath
    expect(screen.getByText("5 photos, 3 items")).toBeInTheDocument();
  });

  it("says plainly when there are no photos yet", async () => {
    fakeSessions([]);
    open();
    expect(await screen.findByRole("heading", { name: "No photos yet" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add photos" })).toHaveAttribute("href", `/shoot/${SID}`);
  });

  it("shows a loading state before the first answer", async () => {
    fakeSessions([group(1, [1])]);
    open();
    expect(await screen.findByRole("status", { name: "Loading" })).toBeInTheDocument();
    await screen.findByRole("list", { name: /order they were shot/ });
  });

  it("new photos appear without reloading, until it is finished", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1])]);
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    expect(frames()).toHaveLength(1);
    s.session.groups.push(group(2, [2]), group(3, [3]));
    await waitFor(() => expect(frames()).toHaveLength(3));
    s.session.finished = true;
    await waitFor(() => expect(screen.getByRole("button", { name: "Reopen" })).toBeInTheDocument());
    await act(async () => void (await new Promise((r) => setTimeout(r, 40)))); // a poll may still be in flight
    const reads = s.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 150))));
    expect(s.reads).toBe(reads); // a finished session is not polled
  });

  it("undo brings a photo back, and the chance ends", async () => {
    const s = fakeSessions([group(1, [1]), group(2, [2, 3])]);
    const user = userEvent.setup();
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    await user.click(frames()[0]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    await waitFor(() => expect(frames()).toHaveLength(1)); // gone at once
    const bar = await screen.findByText("Photo removed.");
    expect(s.calls.map((c) => c.path)).toContain("delete 00000000-0000-4000-8000-000000000001");
    await user.click(within(bar.closest("p")!).getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(frames()).toHaveLength(2));
    expect(s.calls.map((c) => c.path)).toContain("restore 00000000-0000-4000-8000-000000000001");
    expect(screen.queryByText("Photo removed.")).not.toBeInTheDocument();
    // Without Undo, the offer goes away after its time.
    undoWindow.ms = 40;
    await user.click(frames()[1]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    await screen.findByText("Photo removed.");
    await waitFor(() => expect(screen.queryByText("Photo removed.")).not.toBeInTheDocument());
    expect(frames()).toHaveLength(2); // still removed
  });

  it("a failed Undo keeps its button until the photo is back", async () => {
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    await waitFor(() => expect(frames()).toHaveLength(1));
    s.failRestore = 1;
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("That photo wasn't brought back.")).toBeInTheDocument();
    expect(frames()).toHaveLength(1); // still removed, and the way back is still there
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(frames()).toHaveLength(2));
    expect(screen.queryByText("That photo wasn't brought back.")).not.toBeInTheDocument();
  });

  it("a failed Undo is not timed out", async () => {
    undoWindow.ms = 40;
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    s.failRestore = 1;
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await screen.findByText("That photo wasn't brought back.");
    await act(async () => void (await new Promise((r) => setTimeout(r, 120))));
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("the open viewer stays on its photo when a poll adds one before it", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 2/ }))[0]);
    expect(await screen.findByRole("dialog", { name: "Item 2, photo 1 of 1" })).toBeInTheDocument();
    s.session.groups.unshift(group(9, [9]));
    await waitFor(() => expect(screen.getByRole("dialog", { name: "Item 3, photo 1 of 1" })).toBeInTheDocument()); // still the same photo, now item 3
    expect(screen.getByText("3 of 3")).toBeInTheDocument();
  });

  it("a page nobody can see is not polled", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1])]);
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => void (await new Promise((r) => setTimeout(r, 60)))); // one in flight may finish
    const reads = s.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 200))));
    expect(s.reads).toBe(reads);
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
    document.dispatchEvent(new Event("visibilitychange"));
  });

  it("someone else's sheet is not asked for again and again", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([]);
    s.fail = { status: 404, code: "not_found" };
    open();
    await screen.findByText(/isn't here/);
    const reads = s.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 200))));
    expect(s.reads).toBe(reads);
  });

  it("a photo that can't be removed stays, and says so", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.failWrites = { status: 503, code: "homebox_unavailable" };
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    expect(await screen.findByText(/That photo wasn't removed/)).toBeInTheDocument();
    expect(frames()).toHaveLength(1);
  });

  it("unreadable photo is explained, and one still being made is too", async () => {
    fakeSessions([group(1, [1], [], { state: "unreadable" }), group(2, [2], [], { state: "stored" })]);
    const user = userEvent.setup();
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    expect(screen.getByText("Can't be shown")).toBeInTheDocument();
    expect(screen.getByText("Being made")).toBeInTheDocument();
    await user.click(frames()[0]);
    expect(await within(await screen.findByRole("dialog")).findByText(CANT_SHOW)).toBeInTheDocument();
    expect(CANT_SHOW).toBe("This photo can't be shown, but whatsit has kept it.");
    await user.keyboard("{ArrowRight}");
    expect(await within(screen.getByRole("dialog")).findByText(BEING_MADE)).toBeInTheDocument();
  });

  it("a thumbnail that failed to load is tried again after the next poll", async () => {
    sheetPoll.ms = 30;
    fakeSessions([group(1, [1])]);
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    const img = () => frames()[0].querySelector("img");
    fireEvent.error((await waitFor(() => img()!)) as Element);
    expect(img()).toBeNull();
    await waitFor(() => expect(img()).not.toBeNull()); // the next poll gives it another go
    expect(screen.queryByText("Being made")).not.toBeInTheDocument();
  });

  it("keyboard alone can open, move and close", async () => {
    fakeSessions([group(1, [1]), group(2, [2, 3]), group(3, [4])]);
    const user = userEvent.setup();
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    const first = frames()[0];
    expect(first).toHaveAttribute("tabindex", "0"); // the one frame in the tab order
    expect(frames()[1]).toHaveAttribute("tabindex", "-1");
    first.focus();
    expect(first).toHaveAttribute("aria-current", "true");
    await user.keyboard("{ArrowRight}");
    expect(frames()[1]).toHaveFocus();
    expect(frames()[1]).toHaveAttribute("aria-current", "true");
    expect(frames()[0]).not.toHaveAttribute("aria-current");
    await user.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog", { name: "Item 2, photo 1 of 2" });
    await user.keyboard("{ArrowRight}");
    expect(await screen.findByRole("dialog", { name: "Item 2, photo 2 of 2" })).toBeInTheDocument();
    await user.keyboard("{ArrowRight}");
    expect(await screen.findByRole("dialog", { name: "Item 3, photo 1 of 1" })).toBeInTheDocument();
    await user.keyboard("{ArrowLeft}{ArrowLeft}{ArrowLeft}{ArrowLeft}"); // stops at the first
    expect(await screen.findByRole("dialog", { name: "Item 1, photo 1 of 1" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    await waitFor(() => expect(frames()[0]).toHaveFocus()); // back on the frame the viewer ended on
    await user.keyboard("{End}");
    expect(frames()[2]).toHaveFocus();
    await user.keyboard("{Home}");
    expect(frames()[0]).toHaveFocus();
  });

  it("swiping moves between photos", async () => {
    fakeSessions([group(1, [1]), group(2, [2])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    const stage = (await screen.findByRole("dialog")).querySelector(".viewer-stage")!;
    const swipe = (from: number, to: number) => {
      fireEvent.touchStart(stage, { touches: [{ clientX: from, clientY: 100 }] });
      fireEvent.touchEnd(stage, { changedTouches: [{ clientX: to, clientY: 104 }] });
    };
    swipe(300, 100);
    expect(await screen.findByRole("dialog", { name: "Item 2, photo 1 of 1" })).toBeInTheDocument();
    swipe(100, 130); // too short
    expect(screen.getByRole("dialog", { name: "Item 2, photo 1 of 1" })).toBeInTheDocument();
    swipe(100, 300);
    expect(await screen.findByRole("dialog", { name: "Item 1, photo 1 of 1" })).toBeInTheDocument();
  });

  it("on a wide screen the chosen item is shown large beside the sheet, and only Enter opens it", async () => {
    window.matchMedia = vi.fn().mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() });
    const s = fakeSessions([group(1, [1]), group(2, [2, 3])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 2/ }))[0]);
    const side = await screen.findByRole("region", { name: "Item 2" });
    expect(within(side).getAllByRole("button", { name: /^Remove photo/ })).toHaveLength(2); // both photos of the item
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(within(side).getByRole("button", { name: "Remove photo 2 of item 2" }));
    await waitFor(() => expect(s.calls.map((c) => c.path)).toContain("delete 00000000-0000-4000-8000-000000000003"));
    frames()[1].focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("dialog", { name: "Item 2, photo 1 of 1" })).toBeInTheDocument();
    // @ts-expect-error the test's own stand-in
    delete window.matchMedia;
  });

  it("moves an item to another place", async () => {
    const s = fakeSessions([group(1, [1], ["Shed"])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Move to another place" }));
    await user.click(await screen.findByRole("treeitem", { name: /Garage/ }));
    await user.click(screen.getByRole("button", { name: "Use this place" }));
    await waitFor(() => expect(s.calls.some((c) => c.path.startsWith("group"))).toBe(true));
    expect(s.calls.find((c) => c.path.startsWith("group"))?.body).toEqual({ place_id: GARAGE, place_path: ["Garage"] });
    expect(await screen.findByText("Garage")).toBeInTheDocument();
  });

  it("finishes and reopens", async () => {
    const s = fakeSessions([group(1, [1])]);
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Finish" }));
    expect(await screen.findByRole("button", { name: "Reopen" })).toBeInTheDocument();
    expect(screen.getByText("Finished")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    expect(await screen.findByRole("button", { name: "Finish" })).toBeInTheDocument();
    expect(s.calls.map((c) => c.body)).toEqual([{ finished: true }, { finished: false }]);
  });

  it("Add photos makes the shoot screen use this session's collection", async () => {
    const other = "c0000000-0000-4000-8000-0000000000bb";
    localStorage.setItem(PERSON_KEY, JSON.stringify({ id: 1, name: "Ada" }));
    savePrefs(1, { collectionId: other, placeId: "x", placePath: ["X"] });
    fakeSessions([group(1, [1])]);
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("link", { name: "Add photos" }));
    expect(loadPrefs(1)).toEqual({ collectionId: CID, placeId: null, placePath: [] });
    expect(where().pathname).toBe(`/shoot/${SID}`);
  });
});

describe("the contact sheet when things go wrong", () => {
  it("offline with nothing loaded says so and offers to try again", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.fail = "network";
    const user = userEvent.setup();
    open();
    expect(await screen.findByText(/No signal, so this can't be shown/)).toBeInTheDocument();
    s.fail = null;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("list", { name: /order they were shot/ })).toBeInTheDocument();
  });

  it("offline after loading keeps what was shown, and says it may be out of date", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1])]);
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    s.fail = "network";
    expect(await screen.findByText(/No signal\. What you see may be out of date/)).toBeInTheDocument();
    expect(frames()).toHaveLength(1);
    s.fail = null;
    await waitFor(() => expect(screen.queryByText(/No signal/)).not.toBeInTheDocument());
  });

  it("Homebox can't be reached", async () => {
    const s = fakeSessions([]);
    s.fail = { status: 503, code: "homebox_unavailable" };
    open();
    expect(await screen.findByText(/can't reach Homebox right now/)).toBeInTheDocument();
  });

  it("Homebox wants the key again", async () => {
    const s = fakeSessions([]);
    s.fail = { status: 409, code: "homebox_reconnect" };
    open();
    expect(await screen.findByText(/no longer accepts your key/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Reconnect Homebox" })).toHaveAttribute("href", "/connections");
  });

  it("someone else's sheet is not found", async () => {
    const s = fakeSessions([]);
    s.fail = { status: 404, code: "not_found" };
    open();
    expect(await screen.findByText(/isn't here/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to Home" })).toHaveAttribute("href", "/");
  });
});
