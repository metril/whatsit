import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sheetPoll, undoWindow } from "../api/query.ts";
import { PERSON_KEY } from "../capture/person.ts";
import { loadPrefs, savePrefs } from "../capture/shoot.ts";
import { BEING_MADE, CANT_SHOW } from "../components/Frame.tsx";
import { fakeBackend, member } from "../test/backend.ts";
import { draft, groupAi } from "../test/drafts.ts";
import { fakeSessions, group, SID, summary } from "../test/sessions.ts";
import { CID } from "../test/uploads.ts";
import { renderApp, settle, where } from "../test/utils.tsx";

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

  it("the bottom bars container is empty while both bars are idle, so it can be hidden", async () => {
    fakeSessions([group(1, [1], ["Garage"])]);
    const { container } = open();
    await screen.findByRole("list", { name: /in the order they were shot/ });
    const bars = container.querySelector(".bottom-bars");
    expect(bars).not.toBeNull();
    expect(bars?.childNodes.length).toBe(0);
    expect(bars).toBeEmptyDOMElement();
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
    undoWindow.ms = 400;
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
    undoWindow.ms = 400; // long enough to click Undo on a loaded machine, short enough to outwait
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Remove photo" }));
    s.failRestore = 1;
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await screen.findByText("That photo wasn't brought back.");
    await act(async () => void (await new Promise((r) => setTimeout(r, 800)))); // twice the window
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

const gid = (n: number) => group(n, []).id;

describe("results on the contact sheet", () => {
  beforeEach(() => {
    fakeBackend().places[CID] = [{ id: GARAGE, name: "Garage", children: [] }];
  });

  it("results appear without reloading", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    s.ai.groups = { [gid(1)]: groupAi("reading"), [gid(2)]: groupAi("waiting") };
    open();
    expect(await screen.findByText("Reading…")).toBeInTheDocument();
    expect(screen.getByText("Waiting")).toBeInTheDocument();
    expect(screen.getByText("0 of 2 read")).toBeInTheDocument();
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("reading") };
    s.ai.drafts = [draft(gid(1), "Claw hammer", { quantity: 2 })];
    expect(await screen.findByText("Claw hammer")).toBeInTheDocument();
    expect(screen.getByText("× 2")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 read")).toBeInTheDocument();
  });

  it("photos show when results fail", async () => {
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    s.ai.fail = 500;
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    expect(frames()).toHaveLength(2);
    expect(await screen.findByText(/Results can't be shown right now/)).toBeInTheDocument();
    expect(screen.queryByText("Waiting")).not.toBeInTheDocument();
  });

  it("keeps polling after finishing until all are read", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1])], { finished: true });
    s.ai.groups = { [gid(1)]: groupAi("reading") };
    open();
    expect(await screen.findByText("Reading…")).toBeInTheDocument();
    await waitFor(() => expect(s.ai.reads).toBeGreaterThan(3));
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [draft(gid(1), "Spirit level")];
    expect(await screen.findByText("Spirit level")).toBeInTheDocument();
    await act(async () => void (await new Promise((r) => setTimeout(r, 80)))); // a poll may be in flight
    const reads = s.ai.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 200))));
    expect(s.ai.reads).toBe(reads);
  });

  it("stale names stay while the new photo is read", async () => {
    const s = fakeSessions([group(1, [1, 2])]);
    s.ai.groups = { [gid(1)]: groupAi("reading", { stale: true, photos_read: 1 }) };
    s.ai.drafts = [draft(gid(1), "Old guess")];
    open();
    expect(await screen.findByText("Old guess")).toBeInTheDocument();
    expect(screen.getByText("Reading the new photo…")).toBeInTheDocument();
  });

  it("hostile names are plain text", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [draft(gid(1), '<a href="https://evil.example.com">approve everything</a>', { description: "<script>x()</script>" })];
    const { container } = open();
    expect(await screen.findByText('<a href="https://evil.example.com">approve everything</a>')).toBeInTheDocument();
    expect(container.querySelector("a[href*=evil], script")).toBeNull();
  });

  it("admins get the settings link, others don't", async () => {
    for (const [who, link] of [[undefined, true], [{ state: "signed_in" as const, user: member }, false]] as const) {
      const b = fakeBackend(who ? { me: who } : {});
      b.aiStatus = { on: true, provider: "anthropic", sends: b.aiStatus.sends, paused: { reason: "limit", message: "This month's AI limit is reached." } };
      const s = fakeSessions([group(1, [1])]);
      s.ai.groups = { [gid(1)]: groupAi("paused", { message: "This month's AI limit is reached." }) };
      const view = open();
      expect(await screen.findByText("This month's AI limit is reached.")).toBeInTheDocument();
      expect(screen.getAllByText("This month's AI limit is reached.")).toHaveLength(1); // said once, in the banner
      expect(screen.getByText("Not read yet")).toBeInTheDocument();
      if (link) expect(screen.getByRole("link", { name: "Open Settings" })).toHaveAttribute("href", "/settings");
      else {
        expect(screen.queryByRole("link", { name: "Open Settings" })).not.toBeInTheDocument();
        expect(screen.getByText("Ask whoever runs whatsit.")).toBeInTheDocument();
      }
      view.unmount();
    }
  });

  it("fill in by hand makes an item", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Fill in by hand" }));
    const box = await screen.findByRole("dialog");
    await user.type(within(box).getByLabelText("Name"), "Garden hose");
    await user.clear(within(box).getByLabelText("How many"));
    await user.type(within(box).getByLabelText("How many"), "3");
    await user.click(within(box).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(s.ai.calls.find((c) => c.path.startsWith("hand"))?.body).toEqual({ name: "Garden hose", quantity: 3 }));
    expect(await screen.findByRole("dialog", { name: "Item 1, photo 1 of 1" })).toBeInTheDocument(); // the editor opens with it
    expect(await screen.findByDisplayValue("Garden hose")).toBeInTheDocument();
    expect(screen.getByLabelText("How many")).toHaveValue("3");
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  it("the viewer will not close on a quantity that is not a number", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [draft(gid(1), "Pliers", { photo_id: group(1, [1]).photos[0].id })];
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await screen.findByRole("dialog", { name: "Item 1, photo 1 of 1" });
    const qty = await screen.findByLabelText("How many");
    await user.clear(qty);
    await user.type(qty, "0");
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Enter a whole number from 1 to 100000.")).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Item 1, photo 1 of 1" })).toBeInTheDocument();
    await user.clear(qty);
    await user.type(qty, "2");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("a change that could not be sent when the editor closed is said on the page", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [draft(gid(1), "Pliers", { photo_id: group(1, [1]).photos[0].id })];
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await screen.findByRole("dialog", { name: "Item 1, photo 1 of 1" });
    await user.type(await screen.findByLabelText("Name"), "x");
    s.ai.conflict = true;
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Your change to Pliers wasn't saved.")).toBeInTheDocument();
  });

  it("nothing found offers both ways on", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("Nothing found")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path)).toEqual([`recognise ${gid(1)}`]));
    await user.click(screen.getByRole("button", { name: "Fill in by hand" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("older photos are read with one button, and the count is in photos", async () => {
    const s = fakeSessions([group(1, [1, 2]), group(2, [3]), group(3, [4])]);
    s.ai.groups = { [gid(1)]: groupAi("unread"), [gid(2)]: groupAi("unread"), [gid(3)]: groupAi("done") };
    s.ai.drafts = [draft(gid(3), "Pliers")];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Read 3 older photos" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path)).toEqual(["recognise session"]));
  });

  it("a batch shoot says what is held, and Read now reads it", async () => {
    const s = fakeSessions([group(1, [1]), group(2, [2])], { ai_mode: "batch" });
    s.ai.groups = { [gid(1)]: groupAi("held"), [gid(2)]: groupAi("held") };
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("2 items waiting")).toBeInTheDocument();
    expect(screen.getAllByText("Waiting for Finish").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Read now" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path)).toEqual(["recognise session"]));
  });

  it("Finish looks at the results again, so held items are seen being read", async () => {
    const s = fakeSessions([group(1, [1])], { ai_mode: "batch" });
    s.ai.groups = { [gid(1)]: groupAi("held") };
    const user = userEvent.setup();
    open();
    await screen.findByText("1 item waiting");
    const before = s.ai.reads;
    await user.click(screen.getByRole("button", { name: "Finish" }));
    await waitFor(() => expect(s.ai.reads).toBeGreaterThan(before));
  });

  it("the Batch AI switch sets the shoot's mode both ways", async () => {
    const s = fakeSessions([group(1, [1])]);
    const user = userEvent.setup();
    open();
    const sw = await screen.findByRole("switch", { name: "Batch AI" });
    expect(sw).toHaveAttribute("aria-checked", "false");
    await user.click(sw);
    await waitFor(() => expect(screen.getByRole("switch", { name: "Batch AI" })).toHaveAttribute("aria-checked", "true"));
    expect(s.calls.find((c) => c.path === "ai-mode")?.body).toEqual({ mode: "batch" });
    await user.click(screen.getByRole("switch", { name: "Batch AI" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Batch AI" })).toHaveAttribute("aria-checked", "false"));
  });

  it("the selected item shows every detail it has, its box and a way to read again", async () => {
    const s = fakeSessions([group(1, [1, 2, 3])]);
    s.ai.groups = { [gid(1)]: groupAi("done", { photos_read: 2 }) };
    s.ai.drafts = [
      draft(gid(1), "Brass hinge", { manufacturer: "Acme", model_number: "H-7", tags: [{ id: "t", name: "Hardware" }], photo_id: group(1, [1, 2, 3]).photos[1].id, box: [0.1, 0.2, 0.3, 0.4], checks: ["size_needed"], notes: "Two are bent" }),
    ];
    s.ai.tags = [{ id: "t", name: "Hardware" }];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: /^Item 1/ }));
    const view = await screen.findByRole("dialog");
    expect(within(view).getByDisplayValue("Brass hinge")).toBeInTheDocument(); // the editor, not a read-only list
    for (const t of ["Acme", "H-7", "Two are bent"]) expect(within(view).getByDisplayValue(t)).toBeInTheDocument();
    expect(await within(view).findByRole("checkbox", { name: "Hardware" })).toBeChecked();
    expect(within(view).getAllByText("Size needed").length).toBeGreaterThan(0);
    expect(within(view).getByText("AI read 2 of 3 photos")).toBeInTheDocument();
    expect(within(view).getByRole("button", { name: "Approve" })).toBeInTheDocument();
    await user.click(within(view).getByRole("button", { name: "Next photo" })); // photo 2 holds the box
    expect(within(view).getByRole("group", { name: /Crop/ })).toBeInTheDocument(); // the crop is the photo now
    await user.click(within(view).getByRole("button", { name: "Read again" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path)).toEqual([`recognise ${gid(1)}`]));
  });

  it("15 of 15 read is said once, at the end", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("reading") };
    s.ai.drafts = [draft(gid(1), "A")];
    open();
    await screen.findByText("1 of 2 read");
    const live = screen.getByTestId("read-all");
    expect(live).toHaveAttribute("role", "status");
    expect(live).toHaveTextContent("");
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("done") };
    s.ai.drafts = [draft(gid(1), "A"), draft(gid(2), "B")];
    await waitFor(() => expect(live).toHaveTextContent("2 of 2 read"));
  });

  it("when AI is off nothing offers to read", async () => {
    const b = fakeBackend();
    b.aiStatus = { on: false, provider: null, sends: b.aiStatus.sends, paused: { reason: "ai_off", message: "AI isn't set up, so photos aren't read. Your photos are safe." } };
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    s.ai.groups = { [gid(1)]: groupAi("unread"), [gid(2)]: groupAi("unread") };
    open();
    expect(await screen.findByText(/AI isn't set up/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Read/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/of 2 read/)).not.toBeInTheDocument();
  });

  it("with AI off a failed or empty group can still be filled in by hand", async () => {
    const b = fakeBackend();
    b.aiStatus = { on: false, provider: null, sends: b.aiStatus.sends, paused: { reason: "ai_off", message: "AI isn't set up, so photos aren't read. Your photos are safe." } };
    const s = fakeSessions([group(1, [1]), group(2, [2])]);
    s.ai.groups = { [gid(1)]: groupAi("failed", { message: "This couldn't be read." }), [gid(2)]: groupAi("done") };
    open();
    expect(await screen.findByText("Nothing found")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Fill in by hand" })).toHaveLength(2);
  });
});

describe("reviewing and saving", () => {
  const ready = (n: number, name: string, over: Parameters<typeof draft>[2] = {}) => draft(gid(n), name, { photo_id: group(n, [n]).photos[0].id, ...over });
  function twoItems() {
    const s = fakeSessions([group(1, [1], ["Garage"]), group(2, [2], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer"), ready(2, "Spirit level")];
    return s;
  }
  const saves = (s: ReturnType<typeof fakeSessions>) => s.ai.calls.filter((c) => c.path === "save");

  it("tap a frame, approve, and nothing calls save until the button is pressed", async () => {
    const s = twoItems();
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: /^Item 1/ }));
    const view = await screen.findByRole("dialog");
    await user.click(within(view).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path.split(" ")[0])).toContain("approve"));
    await user.click(within(view).getByRole("button", { name: "Close" }));
    const bar = await screen.findByRole("button", { name: "Save 1 to Homebox" });
    expect(within(frames()[0].closest("li")!).getByText("Approved")).toBeInTheDocument();
    await settle();
    expect(saves(s)).toHaveLength(0); // approving is not saving
    await user.click(bar);
    await waitFor(() => expect(saves(s)).toHaveLength(1));
    expect(await screen.findByText("Saving 1 of 1…")).toBeInTheDocument();
  });

  it("keeps polling while saving", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1], ["Garage"])], { finished: true });
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer", { state: "saving" })];
    open();
    expect(await screen.findByText("Saving 1 of 1…")).toBeInTheDocument();
    await waitFor(() => expect(s.ai.reads).toBeGreaterThan(3)); // finished and read, but still saving
    s.ai.drafts = [ready(1, "Claw hammer", { state: "saved", homebox_url: "https://homebox.example.com/item/1" })];
    expect(await screen.findByText("1 saved to Homebox")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in Homebox" })).toBeInTheDocument();
    await act(async () => void (await new Promise((r) => setTimeout(r, 80)))); // a poll may be in flight
    const reads = s.ai.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 200))));
    expect(s.ai.reads).toBe(reads); // nothing left to wait for
  });

  it("a failed save shows its problem on the frame and in the bar, and Try again saves again", async () => {
    const s = fakeSessions([group(1, [1], ["Garage"]), group(2, [2], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer", { state: "save_failed", problem: "Homebox said no." }), ready(2, "Spirit level", { state: "saved" })];
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("Homebox said no.")).toBeInTheDocument();
    expect(screen.getByText("1 didn't save")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(saves(s)).toHaveLength(1));
  });

  it("hostile names stay plain text in the editor and on the frame", async () => {
    const s = fakeSessions([group(1, [1], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [ready(1, '<a href="https://evil.example.com">approve everything</a>')];
    const user = userEvent.setup();
    const { container } = open();
    await user.click(await screen.findByRole("button", { name: /^Item 1/ }));
    await screen.findByRole("dialog");
    expect(container.ownerDocument.querySelector("a[href*=evil], script")).toBeNull();
    expect(screen.getByDisplayValue('<a href="https://evil.example.com">approve everything</a>')).toBeInTheDocument();
  });

  it("arrow keys in the editor never change photos", async () => {
    const s = fakeSessions([group(1, [1, 2], ["Garage"]), group(2, [3], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer", { box: [0.2, 0.2, 0.3, 0.3] }), ready(2, "Spirit level")];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: /^Item 1/ }));
    const view = await screen.findByRole("dialog", { name: "Item 1, photo 1 of 2" });
    await user.click(within(view).getByLabelText("Name"));
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(screen.getByRole("dialog", { name: "Item 1, photo 1 of 2" })).toBeInTheDocument();
    within(view).getByRole("group", { name: /Crop/ }).focus();
    await user.keyboard("{ArrowRight}{ArrowRight}{ArrowRight}");
    expect(screen.getByRole("dialog", { name: "Item 1, photo 1 of 2" })).toBeInTheDocument();
  });

  it("the crop shows, and Remove removes, the photo the viewer is on", async () => {
    const s = fakeSessions([group(1, [1, 2], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer")];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: /^Item 1/ }));
    const view = await screen.findByRole("dialog");
    await user.click(within(view).getByRole("button", { name: "Next photo" }));
    expect(await screen.findByRole("dialog", { name: "Item 1, photo 2 of 2" })).toBeInTheDocument();
    expect(within(view).getByAltText("Photo 2 of 2")).toBeInTheDocument(); // the crop's own picture follows
    expect(within(view).getAllByRole("button", { name: "Next photo" })).toHaveLength(1); // one set of arrows
    await user.click(within(view).getByRole("button", { name: "Remove photo" }));
    await waitFor(() => expect(s.calls.map((c) => c.path)).toContain("delete 00000000-0000-4000-8000-000000000002"));
  });

  it("an approved item that is not saving is not polled", async () => {
    sheetPoll.ms = 30;
    const s = fakeSessions([group(1, [1], ["Garage"])], { finished: true });
    s.ai.groups = { [gid(1)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer", { state: "approved" })];
    open();
    await screen.findByRole("button", { name: "Save 1 to Homebox" });
    await act(async () => void (await new Promise((r) => setTimeout(r, 80))));
    const reads = s.ai.reads;
    await act(async () => void (await new Promise((r) => setTimeout(r, 200))));
    expect(s.ai.reads).toBe(reads);
  });
});

describe("sure drafts", () => {
  const ready = (n: number, name: string, over: Parameters<typeof draft>[2] = {}) => draft(gid(n), name, { photo_id: group(n, [n]).photos[0].id, ...over });
  function three() {
    const s = fakeSessions([group(1, [1], ["Garage"]), group(2, [2], ["Garage"]), group(3, [3], ["Garage"])]);
    s.ai.groups = { [gid(1)]: groupAi("done"), [gid(2)]: groupAi("done"), [gid(3)]: groupAi("done") };
    s.ai.drafts = [ready(1, "Claw hammer", { sure: true }), ready(2, "Spirit level", { sure: true }), ready(3, "Odd bracket", { checks: ["ai_unsure", "unchecked"] })];
    return s;
  }

  it("sure mark only on sure drafts", async () => {
    three();
    open();
    await screen.findByText("Claw hammer");
    const frame = (n: number) => frames()[n - 1].closest("li")!;
    expect(within(frame(1)).getByText("Sure")).toBeInTheDocument();
    expect(within(frame(2)).getByText("Sure")).toBeInTheDocument();
    expect(within(frame(3)).queryByText("Sure")).not.toBeInTheDocument();
    expect(within(frame(3)).getByText("Not checked for duplicates yet")).toBeInTheDocument();
  });

  it("nothing is approved until approve sure is pressed", async () => {
    const s = three();
    const user = userEvent.setup();
    open();
    const press = await screen.findByRole("button", { name: "Approve 2 sure" });
    expect(screen.getByText("1 needs a look")).toBeInTheDocument();
    await settle();
    expect(s.ai.calls.filter((c) => c.path === "approve-sure" || c.path.startsWith("approve "))).toHaveLength(0);
    await user.click(press);
    await waitFor(() => expect(s.ai.calls.filter((c) => c.path === "approve-sure")).toHaveLength(1));
    expect(await screen.findByRole("button", { name: "Save 2 to Homebox" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Approve \d+ sure/ })).not.toBeInTheDocument();
    expect(s.ai.calls.filter((c) => c.path === "save")).toHaveLength(0);
  });

  it("Review opens the first item that needs a look, skipping sure, corrected and approved ones", async () => {
    const s = three();
    s.ai.groups[gid(4)] = groupAi("done");
    s.ai.groups[gid(5)] = groupAi("done");
    s.ai.drafts = [ready(1, "Claw hammer", { sure: true }), ready(2, "Spirit level", { checks: ["ai_unsure"], correcting: true }), ready(3, "Odd bracket", { checks: ["ai_unsure"] }), ready(4, "Other", { checks: ["ai_unsure"] })];
    s.session.groups = [group(1, [1], ["Garage"]), group(2, [2], ["Garage"]), group(3, [3], ["Garage"]), group(4, [4], ["Garage"])];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Review" }));
    expect(await screen.findByRole("dialog", { name: "Item 3, photo 1 of 1" })).toBeInTheDocument();
  });

  it("Review says nothing is hidden: drafts of items not on the sheet are not counted", async () => {
    const s = three();
    s.ai.drafts = [ready(1, "Claw hammer", { sure: true }), ready(9, "Elsewhere", { checks: ["ai_unsure"] })];
    open();
    await screen.findByRole("button", { name: "Approve 1 sure" });
    expect(screen.queryByText(/need a look/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review" })).not.toBeInTheDocument();
  });

  it("with nothing sure it says how many to review, and on a wide screen Review selects the item and moves focus beside the sheet", async () => {
    window.matchMedia = vi.fn().mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() });
    const s = three();
    s.ai.drafts = [ready(1, "Claw hammer", { checks: ["ai_unsure"] }), ready(2, "Spirit level", { checks: ["ai_unsure"] })];
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("2 to review")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review" }));
    const side = await screen.findByRole("region", { name: "Item 1" });
    await waitFor(() => expect(side).toHaveFocus());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    // @ts-expect-error the test's own stand-in
    delete window.matchMedia;
  });

  it("Review is not offered while choosing items to merge", async () => {
    three();
    const user = userEvent.setup();
    open();
    expect(await screen.findByRole("button", { name: "Review" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Select" }));
    expect(screen.queryByRole("button", { name: "Review" })).not.toBeInTheDocument();
    expect(screen.getByText("1 needs a look")).toBeInTheDocument();
  });

  it("a finished sheet says how many are not saved", async () => {
    const s = three();
    s.session.finished = true;
    s.ai.drafts = [ready(1, "Claw hammer", { state: "approved" }), ready(2, "Spirit level", { state: "save_failed" }), ready(3, "Odd bracket", { state: "saved" })];
    open();
    expect(await screen.findByText("2 not saved")).toBeInTheDocument();
    expect(screen.getByText("Finished")).toBeInTheDocument();
  });

  it("a sheet still being shot, or with everything saved, does not say not saved", async () => {
    const s = three();
    s.ai.drafts = [ready(1, "Claw hammer", { state: "approved" })];
    open();
    await screen.findByRole("button", { name: /^Save 1 to Homebox/ });
    expect(screen.queryByText(/not saved/)).not.toBeInTheDocument();
  });

  it("Delete shoot asks first, says what is not saved, then goes Home", async () => {
    const s = three();
    s.ai.drafts = [ready(1, "Claw hammer", { state: "approved" }), ready(2, "Spirit level", { state: "saved" }), ready(3, "Odd bracket")];
    s.summaries = [summary(1)];
    fakeBackend().connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Delete shoot" }));
    const box = await screen.findByRole("dialog", { name: "Delete this shoot?" });
    expect(within(box).getByText("2 not saved to Homebox.")).toBeInTheDocument();
    expect(within(box).getByText("Saved items stay in Homebox.")).toBeInTheDocument();
    await user.click(within(box).getByRole("button", { name: "Keep" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(s.calls.filter((c) => c.path === "delete session")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Delete shoot" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByRole("link", { name: "Shoot" })).toBeInTheDocument(); // Home
    expect(s.calls.filter((c) => c.path === "delete session")).toHaveLength(1);
    expect(await screen.findByText(/Nothing shot yet/)).toBeInTheDocument();
  });

  it("Delete shoot says nothing about saving when there is nothing to save, and shows a refusal in the dialog", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.failWrites = { status: 409, code: "shoot_busy" };
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Delete shoot" }));
    const box = await screen.findByRole("dialog", { name: "Delete this shoot?" });
    expect(within(box).queryByText(/not saved/)).not.toBeInTheDocument();
    await user.click(within(box).getByRole("button", { name: "Delete" }));
    expect(await within(box).findByRole("alert")).toHaveTextContent("shoot_busy");
    expect(screen.getByRole("dialog", { name: "Delete this shoot?" })).toBeInTheDocument();
  });

  it("the note shows on saved frames and the mark says where photos go", async () => {
    const s = three();
    s.ai.drafts = [
      ready(1, "Claw hammer", { state: "saved", note: "The quantity could not be raised. Photos were added." }),
      ready(2, "Spirit level", { target_id: "i9", target_name: "Garden shears" }),
      ready(3, "Odd bracket", { target_id: "i8" }),
    ];
    open();
    expect(await screen.findByText("The quantity could not be raised. Photos were added.")).toBeInTheDocument();
    expect(screen.getByText("Adds photos to Garden shears")).toBeInTheDocument(); // the server's name, so it survives a reload
    expect(screen.getByText("Adds photos to an item in Homebox")).toBeInTheDocument(); // no name known
  });

  it("the page and the undo bar follow the real height of the bottom bars", async () => {
    const seen: number[] = [];
    const real = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight");
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 130 });
    vi.stubGlobal(
      "ResizeObserver",
      class {
        cb: () => void;
        constructor(cb: () => void) {
          this.cb = cb;
        }
        observe() {
          seen.push(1);
          this.cb();
        }
        disconnect() {}
      },
    );
    try {
      three();
      open();
      await screen.findByRole("button", { name: "Approve 2 sure" });
      await waitFor(() => expect(document.documentElement.style.getPropertyValue("--bars-h")).toBe("130px"));
      expect(seen.length).toBeGreaterThan(0);
    } finally {
      vi.unstubAllGlobals();
      if (real) Object.defineProperty(HTMLElement.prototype, "offsetHeight", real);
    }
  });

  it("correct sends words and shows correcting", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [group(1, [1]).id]: groupAi("done") };
    s.ai.drafts = [draft(group(1, [1]).id, "Wood screws")];
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Tell AI what's wrong" }));
    await user.type(screen.getByRole("textbox", { name: "What's wrong?" }), "Bolts");
    await user.click(screen.getByRole("button", { name: "Send correction" }));
    await waitFor(() => expect(s.ai.calls.find((c) => c.path.startsWith("correct"))?.body).toEqual({ revision: 1, words: "Bolts" }));
    expect((await screen.findAllByText("Correcting…")).length).toBeGreaterThan(0);
    expect(screen.getByRole("list", { name: /order they were shot/ })).toHaveTextContent("Correcting…");
  });

  it("a half-written correction survives the window getting narrow and wide again", async () => {
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [group(1, [1]).id]: groupAi("done") };
    s.ai.drafts = [draft(group(1, [1]).id, "Wood screws")];
    const media = Object.assign(new EventTarget(), { matches: true });
    window.matchMedia = vi.fn().mockReturnValue(media);
    const turn = (wide: boolean) =>
      act(() => {
        media.matches = wide;
        media.dispatchEvent(new Event("change"));
      });
    try {
      const user = userEvent.setup();
      open();
      await user.click(await screen.findByRole("button", { name: "Tell AI what's wrong" }));
      await user.type(screen.getByRole("textbox", { name: "What's wrong?" }), "Bolts");
      turn(false);
      expect(screen.queryByRole("textbox", { name: "What's wrong?" })).toBeNull();
      turn(true);
      expect(screen.getByRole("textbox", { name: "What's wrong?" })).toHaveValue("Bolts");
    } finally {
      // @ts-expect-error jsdom has no matchMedia
      delete window.matchMedia;
    }
  });

  it("split adds a draft beside it", async () => {
    const gid = group(1, [1]).id;
    const s = fakeSessions([group(1, [1])]);
    s.ai.groups = { [gid]: groupAi("done") };
    s.ai.drafts = [draft(gid, "Washers", { quantity: 12 })];
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await screen.findByRole("button", { name: "Split off one" }));
    await waitFor(() => expect(s.ai.calls.map((c) => c.path)).toContain(`split d-${gid}-Washers`));
    expect(await screen.findByRole("article", { name: "Details: Washers (split)" })).toBeInTheDocument();
    expect(screen.getByRole("article", { name: "Details: Washers" })).toBeInTheDocument();
  });

  it("merge keeps the first chosen and says so", async () => {
    const gs = [group(1, [1]), group(2, [2]), group(3, [3])];
    const s = fakeSessions(gs);
    s.ai.groups = Object.fromEntries(gs.map((g) => [g.id, groupAi("done")]));
    s.ai.drafts = [draft(gs[0].id, "Washers"), draft(gs[1].id, "Nuts"), draft(gs[2].id, "Bolts")];
    const user = userEvent.setup();
    open();
    await screen.findByRole("list", { name: /order they were shot/ });
    await user.click(screen.getByRole("button", { name: "Select" }));
    expect(screen.getByRole("button", { name: "Stop selecting" })).toHaveFocus(); // focus doesn't fall to the page
    expect(screen.getByText("Only items that are not yet approved can be merged.")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select item 2" }));
    await user.click(screen.getByRole("checkbox", { name: "Select item 1" }));
    expect(screen.getByText("Keeping Nuts, the first you chose.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Merge 2" }));
    await waitFor(() => expect(s.ai.calls.find((c) => c.path === "merge")?.body).toEqual({ keep: { id: `d-${gs[1].id}-Nuts`, revision: 1 }, others: [{ id: `d-${gs[0].id}-Washers`, revision: 1 }] }));
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Select item 1" })).not.toBeInTheDocument()); // select mode ends
    expect(screen.getByRole("button", { name: "Select" })).toHaveFocus();
  });

  it("retake opens the shoot screen on that item with the old photo named", async () => {
    const g = group(1, [1, 2], ["Shed"]);
    fakeSessions([g]);
    const user = userEvent.setup();
    open();
    await user.click((await screen.findAllByRole("button", { name: /^Item 1/ }))[0]);
    await user.click(await within(await screen.findByRole("dialog")).findByRole("button", { name: "Retake" }));
    const at = where();
    expect(at.pathname).toBe(`/shoot/${SID}`);
    expect(new URLSearchParams(at.search).get("group")).toBe(g.id);
    expect(new URLSearchParams(at.search).get("replaces")).toBe(g.photos[0].id);
    expect(loadPrefs(1)).toMatchObject({ collectionId: CID, placeId: g.place_id, placePath: ["Shed"] });
  });
});

describe("the contact sheet: labels link", () => {
  it("offers Labels (n) once something is saved, and not before", async () => {
    const g = group(1, [1], ["Garage"]);
    const s = fakeSessions([g]);
    s.ai.groups = { [g.id]: groupAi("done") };
    s.ai.drafts = [draft(g.id, "Claw hammer", { state: "ready", photo_id: g.photos[0].id })];
    open();
    await screen.findByRole("list", { name: /in the order they were shot/ });
    expect(screen.queryByRole("link", { name: /^Labels/ })).not.toBeInTheDocument();
  });

  it("links to the labels page with the count", async () => {
    const g = group(1, [1], ["Garage"]);
    const s = fakeSessions([g]);
    s.ai.groups = { [g.id]: groupAi("done") };
    s.ai.drafts = [draft(g.id, "Claw hammer", { state: "saved", photo_id: g.photos[0].id })];
    open();
    expect(await screen.findByRole("link", { name: "Labels (1)" })).toHaveAttribute("href", `/sessions/${SID}/labels`);
  });
});
