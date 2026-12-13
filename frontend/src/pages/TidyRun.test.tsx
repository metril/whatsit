import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import { sheetPoll, tidyPoll } from "../api/query.ts";
import { fakeBackend } from "../test/backend.ts";
import { server } from "../test/server.ts";
import { fakeTidy, tidyItem, TID } from "../test/tidy.ts";
import { isOff, renderApp } from "../test/utils.tsx";

const online = (v: boolean) => Object.defineProperty(navigator, "onLine", { configurable: true, get: () => v });
beforeEach(() => {
  tidyPoll.ms = 3_600_000;
  fakeBackend();
});
afterEach(() => {
  tidyPoll.ms = 5000;
  online(true);
});
const open = () => renderApp(`/tidy/${TID}`);
const box = (name: RegExp | string) => screen.findByRole("checkbox", { name });
const last = (f: ReturnType<typeof fakeTidy>, path: string) => f.calls.filter((c) => c.path === path).at(-1)?.body as Record<string, unknown>;

describe("the tidy run", () => {
  it("suggestions start unticked, with now and suggested", async () => {
    fakeTidy();
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    for (const c of screen.getAllByRole("checkbox")) expect(c).not.toBeChecked();
    expect(screen.getByText("A red steel toolbox")).toBeInTheDocument();
    expect(screen.getByText("Seen in the photo")).toBeInTheDocument();
    expect(screen.getByText("Garage › Shelf A")).toBeInTheDocument();
    expect(screen.getByText("Garage › Shelf B")).toBeInTheDocument();
    expect(screen.getByText("new")).toBeInTheDocument();
  });

  it("tick all sure skips replacements new tags and place", async () => {
    const f = fakeTidy();
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Tick all sure" }));
    expect(await box(/Description/)).toBeChecked(); // fills an empty field
    expect(screen.getByRole("checkbox", { name: /^Name/ })).not.toBeChecked(); // replaces one
    expect(screen.getByRole("checkbox", { name: /tools/ })).toBeChecked(); // existing tag
    expect(screen.getByRole("checkbox", { name: /red things/ })).not.toBeChecked(); // new tag
    expect(screen.getByRole("checkbox", { name: /Place/ })).not.toBeChecked();
    expect(f.calls.some((c) => c.path === "approve")).toBe(false);
    expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("1 item with something ticked");
  });

  it("a chat tidy starts unticked and has no tick all sure", async () => {
    const f = fakeTidy();
    f.tidy.origin = "chat";
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    for (const c of screen.getAllByRole("checkbox")) expect(c).not.toBeChecked();
    expect(screen.queryByRole("button", { name: "Tick all sure" })).not.toBeInTheDocument();
  });

  it("a chat tidy offers no Suggest again", async () => {
    const suggestions = [{ field: "description" as const, now: "Edited", value: "A box", reason: "r", sure: false, fills: false, changed: true }];
    const f = fakeTidy([tidyItem(1, { suggestions, tags: [], place: null })]);
    f.tidy.origin = "chat";
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.queryByRole("button", { name: "Suggest again" })).not.toBeInTheDocument();
  });

  it("a reached row offers no Suggest again", async () => {
    const suggestions = [{ field: "description" as const, now: "Edited", value: "A box", reason: "r", sure: true, fills: false, changed: true }];
    fakeTidy([tidyItem(1, { suggestions, tags: [], place: null, reached: true })]);
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.getByRole("button", { name: "Mark as saved" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Suggest again" })).not.toBeInTheDocument();
  });

  it("a superseded row points to the newer save and offers no Mark as saved", async () => {
    fakeTidy([tidyItem(1, { state: "dismissed", superseded: true })]);
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.getByText(/saved again since/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mark as saved" })).not.toBeInTheDocument();
  });

  it("a set-aside row that may be in Homebox offers no Suggest again", async () => {
    fakeTidy([tidyItem(1, { state: "dismissed", reached: true })]);
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.queryByRole("button", { name: "Suggest again" })).not.toBeInTheDocument();
  });

  it("a set-aside or failed row that may be in Homebox can be marked as saved", async () => {
    const f = fakeTidy([tidyItem(1, { state: "failed", reached: true })]);
    const user = userEvent.setup();
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.queryByRole("button", { name: "Suggest again" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark as saved" }));
    await waitFor(() => expect(f.calls.some((c) => c.path === "confirm")).toBe(true));
  });

  it("a reached ready row offers no Not now", async () => {
    fakeTidy([tidyItem(1, { reached: true, suggestions: [{ field: "description" as const, now: "", value: "A box", reason: "r", sure: true, fills: true, changed: false }], tags: [], place: null })]);
    open();
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.queryByRole("button", { name: "Not now" })).not.toBeInTheDocument();
  });

  it("changed field cannot be ticked", async () => {
    const suggestions = [{ field: "description" as const, now: "Edited", value: "A box", reason: "r", sure: true, fills: false, changed: true }];
    fakeTidy([tidyItem(1, { suggestions, tags: [], place: null })]);
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("Changed in Homebox")).toBeInTheDocument();
    expect(await box(/Description/)).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Tick all sure" }));
    expect(screen.getByRole("checkbox", { name: /Description/ })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Suggest again" })).toBeInTheDocument();
  });

  it("Suggest again asks again with the revision", async () => {
    const suggestions = [{ field: "description" as const, now: "Edited", value: "A box", reason: "r", sure: true, fills: false, changed: true }];
    const f = fakeTidy([tidyItem(1, { suggestions, tags: [], place: null })]);
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Suggest again" }));
    await waitFor(() => expect(last(f, "again")).toEqual({ revision: 2 }));
  });

  it("a network failure keeps the same request id", async () => {
    const f = fakeTidy();
    f.approveFails = [{ status: 0, code: "", message: "" }];
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await screen.findByRole("alert");
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "approve")).toHaveLength(2));
    const [a, b] = f.calls.filter((c) => c.path === "approve").map((c) => c.body as Record<string, unknown>);
    expect(typeof a.request_id).toBe("string");
    expect(b).toEqual(a);
    expect(await screen.findByText(/Saved/)).toBeInTheDocument();
  });

  it("save sends only ticked fields; after a server error the ticks stay and save works again", async () => {
    const f = fakeTidy();
    f.approveFails = [{ status: 500, code: "server_error", message: "Homebox hiccup." }];
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    await user.click(screen.getByRole("checkbox", { name: /red things/ }));
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    expect(await screen.findByText("Homebox hiccup.")).toBeInTheDocument();
    // the server moved the revision on: the item is read again and the ticks are still there
    await waitFor(() => expect(f.calls.filter((c) => c.path === "approve")).toHaveLength(1));
    await waitFor(() => expect(isOff(screen.getByRole("button", { name: "Save ticked" }))).toBe(false));
    expect(screen.getByRole("checkbox", { name: /Description/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /red things/ })).toBeChecked();
    expect(screen.queryByRole("checkbox", { name: /^Name/, checked: true })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "approve")).toHaveLength(2));
    const [a, b] = f.calls.filter((c) => c.path === "approve").map((c) => c.body as Record<string, unknown>);
    expect(a).toMatchObject({ revision: 2, fields: ["description"], tags: ["red things"], place: false });
    expect(b).toMatchObject({ revision: 3, fields: ["description"], tags: ["red things"], place: false });
    expect(b.request_id).not.toBe(a.request_id);
    expect(await screen.findByText(/Saved/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("after a server error, ticks for what changed or went are dropped and said", async () => {
    const f = fakeTidy();
    f.approveFails = [{ status: 500, code: "server_error", message: "Homebox hiccup." }];
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    await user.click(screen.getByRole("checkbox", { name: /tools/ }));
    await user.click(screen.getByRole("checkbox", { name: /red things/ }));
    // meanwhile: the description changed in Homebox and the "tools" tag is no longer suggested
    f.tidy.items[0].suggestions[0].changed = true;
    f.tidy.items[0].tags = f.tidy.items[0].tags.filter((t) => t.name !== "tools");
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await screen.findByText("Homebox hiccup.");
    await waitFor(() => expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("2 ticks cleared: 1 changed in Homebox, 1 no longer suggested."));
    expect(screen.getByRole("checkbox", { name: /Description/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /red things/ })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "approve")).toHaveLength(2));
    expect(f.calls.filter((c) => c.path === "approve")[1].body).toMatchObject({ fields: [], tags: ["red things"] });
  });

  it("ticks cleared note goes away after the next tick", async () => {
    const f = fakeTidy();
    f.approveFails = [{ status: 500, code: "server_error", message: "Homebox hiccup." }];
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    await user.click(screen.getByRole("checkbox", { name: /red things/ }));
    f.tidy.items[0].suggestions[0].changed = true;
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await waitFor(() => expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("1 tick cleared: changed in Homebox."));
    await user.click(screen.getByRole("checkbox", { name: /tools/ }));
    expect(screen.getByRole("status", { name: "Ticked" })).not.toHaveTextContent("cleared");
  });

  it("tick all sure leaves a reached item alone", async () => {
    fakeTidy([tidyItem(1, { reached: true })]);
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Tick all sure" }));
    for (const c of screen.getAllByRole("checkbox")) expect(c).not.toBeChecked();
    expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("0 items with something ticked");
  });

  it("the ticks cleared note goes away by itself after 8 seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const f = fakeTidy();
      f.approveFails = [{ status: 500, code: "server_error", message: "Homebox hiccup." }];
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      open();
      await user.click(await box(/Description/));
      f.tidy.items[0].suggestions[0].changed = true;
      await user.click(screen.getByRole("button", { name: "Save ticked" }));
      await waitFor(() => expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("1 tick cleared"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(7500);
      });
      expect(screen.getByRole("status", { name: "Ticked" })).toHaveTextContent("cleared");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(screen.getByRole("status", { name: "Ticked" })).not.toHaveTextContent("cleared");
    } finally {
      vi.useRealTimers();
    }
  });

  it("reached item offers mark as saved, then undo", async () => {
    const f = fakeTidy([tidyItem(1, { reached: true })]);
    const user = userEvent.setup();
    open();
    expect(await screen.findByText("This change reached Homebox, but the reply was lost.")).toBeInTheDocument();
    for (const c of screen.getAllByRole("checkbox")) expect(c).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save ticked" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark as saved" }));
    expect(await screen.findByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(last(f, "confirm")).toEqual({ revision: 2 });
    expect(f.calls.some((c) => c.path === "approve")).toBe(false);
  });

  it("mark as saved shows changed when Homebox differs", async () => {
    const f = fakeTidy([tidyItem(1, { reached: true })]);
    f.confirmFails = [{ status: 409, code: "item_changed", message: "Homebox doesn't hold this change: name.", changes: ["name"] }];
    f.tidy.items[0].suggestions[1].changed = true;
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Mark as saved" }));
    expect(await screen.findByText(/Homebox doesn't hold this change after all/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Changed in Homebox")).toBeInTheDocument());
    expect(screen.queryByText("This change reached Homebox, but the reply was lost.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save ticked" })).toBeInTheDocument();
  });

  it("save needs something ticked", async () => {
    const f = fakeTidy();
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Save ticked" }));
    expect(f.calls.some((c) => c.path === "approve")).toBe(false);
    expect(isOff(screen.getByRole("button", { name: "Save ticked" }))).toBe(true);
  });

  it("a stale save says so and reads the item again", async () => {
    const f = fakeTidy();
    f.approveFails = [{ status: 409, code: "stale", message: "This changed. Have another look." }];
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    expect(await screen.findByText("This changed. Have another look.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: /Description/ })).not.toBeChecked());
  });

  it("not now dismisses the item", async () => {
    const f = fakeTidy();
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Not now" }));
    await waitFor(() => expect(last(f, "dismiss")).toEqual({ revision: 2 }));
  });

  it("undo asks when changed", async () => {
    const f = fakeTidy([tidyItem(1, { state: "saved", applied: ["description"], saved_at: "2026-12-10T11:00:00Z" })]);
    f.undoFails = [{ status: 409, code: "item_changed", message: "Changed in Homebox since saving: description.", changes: ["description"] }];
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getAllByText(/description/).length).toBeGreaterThan(0);
    await user.click(within(dialog).getByRole("button", { name: "Undo anyway" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "undo")).toHaveLength(2));
    expect(f.calls.filter((c) => c.path === "undo").map((c) => c.body)).toEqual([{ revision: 2 }, { revision: 2, anyway: true }]);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("undo with no place to go back to says what is left", async () => {
    const f = fakeTidy([tidyItem(1, { state: "saved", applied: ["place"], saved_at: "2026-12-10T11:00:00Z" })]);
    f.undoProblem = "Everything else is back. Move it back in Homebox.";
    const user = userEvent.setup();
    open();
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Everything else is back. Move it back in Homebox.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
  });

  it("hostile suggestion is plain text", async () => {
    const evil = '<img src=x onerror="alert(1)"><b>bold</b>';
    const suggestions = [{ field: "description" as const, now: null, value: evil, reason: "<script>x</script>", sure: true, fills: true, changed: false }];
    fakeTidy([tidyItem(1, { suggestions, tags: [{ id: null, name: "<i>x</i>", new: true, sure: false }], place: null })]);
    const { container } = open();
    expect(await screen.findByText(evil)).toBeInTheDocument();
    expect(screen.getByText("<script>x</script>")).toBeInTheDocument();
    expect(container.querySelector("img[onerror], script, b, i")).toBeNull();
  });

  it("shows the pause reason while items wait", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    fakeTidy([tidyItem(1, { state: "queued", suggestions: [], tags: [], place: null })]);
    open();
    expect(await screen.findByText("The monthly AI limit is reached.")).toBeInTheDocument();
    expect(screen.getByText("Waiting its turn.")).toBeInTheDocument();
  });

  it("polls while something is queued", async () => {
    tidyPoll.ms = 30;
    const f = fakeTidy([tidyItem(1, { state: "queued", suggestions: [], tags: [], place: null })]);
    open();
    await screen.findByText("Waiting its turn.");
    Object.assign(f.tidy.items[0], tidyItem(1));
    expect(await screen.findByRole("button", { name: "Save ticked" }, { timeout: 3000 })).toBeInTheDocument();
  });

  it("offline disables the page", async () => {
    fakeTidy();
    open();
    await screen.findByRole("button", { name: "Save ticked" });
    act(() => {
      online(false);
      window.dispatchEvent(new Event("offline"));
    });
    expect(await screen.findByText("Tidy needs a connection.")).toBeInTheDocument();
    expect(isOff(screen.getByRole("button", { name: "Tick all sure" }))).toBe(true);
    expect(screen.getByRole("checkbox", { name: /Description/ })).toBeDisabled();
  });

  it("focus goes to the heading for the state", async () => {
    fakeTidy();
    open();
    await waitFor(() => expect(screen.getByRole("heading", { name: "Suggestions" })).toHaveFocus());
  });

  it("focus stays where the person is ticking when another item arrives", async () => {
    tidyPoll.ms = 30;
    const f = fakeTidy([tidyItem(1), tidyItem(2, { state: "queued", suggestions: [], tags: [], place: null })]);
    const user = userEvent.setup();
    open();
    await user.click(await box(/Description/));
    const tick = screen.getByRole("checkbox", { name: /Description/ });
    await waitFor(() => expect(tick).toHaveFocus());
    Object.assign(f.tidy.items[1], tidyItem(2));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Save ticked" })).toHaveLength(2), { timeout: 3000 });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(tick).toHaveFocus();
    expect(tick).toBeChecked();
  });

  it("the undo problem is announced", async () => {
    fakeTidy([tidyItem(1, { state: "undone", problem: "Everything else is back. Move it back in Homebox." })]);
    open();
    expect(await screen.findByRole("status", { name: "Note" })).toHaveTextContent("Move it back in Homebox.");
  });

  it("reads the AI status while items wait and stops when none do", async () => {
    sheetPoll.ms = 30;
    tidyPoll.ms = 30;
    try {
      const b = fakeBackend();
      let asked = 0;
      server.use(http.get("/api/v1/ai/status", () => (asked++, HttpResponse.json(structuredClone(b.aiStatus)))));
      const f = fakeTidy([tidyItem(1, { state: "queued", suggestions: [], tags: [], place: null })]);
      open();
      await screen.findByText("Waiting its turn.");
      b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
      expect(await screen.findByText("The monthly AI limit is reached.", {}, { timeout: 3000 })).toBeInTheDocument();
      Object.assign(f.tidy.items[0], tidyItem(1)); // nothing waits any more
      await screen.findByRole("button", { name: "Save ticked" }, { timeout: 3000 });
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100));
      });
      const then = asked;
      await act(async () => {
        await new Promise((r) => setTimeout(r, 200));
      });
      expect(asked).toBe(then);
    } finally {
      sheetPoll.ms = 3000;
    }
  });

  it("announces how many are ready", async () => {
    fakeTidy();
    open();
    expect(await screen.findByRole("status", { name: "Progress" })).toHaveTextContent("1 ready to look at");
  });
});
