import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { draft, groupAi } from "../test/drafts.ts";
import { FrameResult } from "./FrameResult.tsx";

const G = "g1";
function show(ai: Parameters<typeof FrameResult>[0]["ai"], drafts = [] as ReturnType<typeof draft>[], canRead = true) {
  const onRead = vi.fn();
  const onHand = vi.fn();
  render(<FrameResult ai={ai} drafts={drafts} canRead={canRead} onRead={onRead} onHand={onHand} />);
  return { onRead, onHand };
}

describe("under a frame", () => {
  it("each state shows its text and actions", async () => {
    const user = userEvent.setup();
    const cases: [string, Parameters<typeof FrameResult>[0]["ai"], ReturnType<typeof draft>[], string[], string[]][] = [
      ["waiting", groupAi("waiting"), [], ["Waiting"], []],
      ["reading", groupAi("reading"), [], ["Reading…"], []],
      ["paused", groupAi("paused", { message: "Limit reached." }), [], ["Not read yet"], []],
      ["unread", groupAi("unread"), [], ["Not read yet"], ["Read"]],
      ["failed", groupAi("failed", { message: "AI couldn't make sense of this." }), [], ["AI couldn't make sense of this."], ["Try again", "Fill in by hand"]],
      ["nothing", groupAi("done"), [], ["Nothing found"], ["Try again", "Fill in by hand"]],
      ["done", groupAi("done"), [draft(G, "Wood screws", { quantity: 12, size: "M3 x 8" }), draft(G, "Washers"), draft(G, "Nuts")], ["Wood screws", "× 12", "M3 x 8", "+2 more"], []],
    ];
    for (const [, ai, drafts, texts, actions] of cases) {
      const { unmount } = render(<FrameResult ai={ai} drafts={drafts} canRead onRead={() => {}} onHand={() => {}} />);
      for (const t of texts) expect(screen.getByText(t)).toBeInTheDocument();
      expect(screen.queryAllByRole("button").map((b) => b.textContent)).toEqual(actions);
      unmount();
    }
    const { onRead, onHand } = show(groupAi("failed", { message: "x" }));
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await user.click(screen.getByRole("button", { name: "Fill in by hand" }));
    expect(onRead).toHaveBeenCalledTimes(1);
    expect(onHand).toHaveBeenCalledTimes(1);
  });

  it("marks use the words of the contact sheet", () => {
    show(groupAi("done"), [draft(G, "A", { checks: ["size_needed", "assortment"] }), draft(G, "B", { checks: ["size_unconfirmed", "ai_unsure", "size_needed"] })]);
    for (const t of ["Size needed", "Check size", "Mixed box", "Not sure"]) expect(screen.getAllByText(t)).toHaveLength(1);
  });

  it("stale names stay, dimmed, while the new photo is read", () => {
    show(groupAi("reading", { stale: true }), [draft(G, "Old name")]);
    expect(screen.getByText("Old name")).toBeInTheDocument();
    expect(screen.getByText("Reading the new photo…")).toBeInTheDocument();
    expect(screen.getByText("Old name").closest("[data-stale]")).not.toBeNull();
  });

  it("hostile names are plain text", () => {
    const evil = '<img src=x onerror="alert(1)"> <a href="https://evil.example.com">click</a>';
    const { container } = render(<FrameResult ai={groupAi("done")} drafts={[draft(G, evil, { size: "<b>big</b>" })]} canRead onRead={() => {}} onHand={() => {}} />);
    expect(screen.getByText(evil)).toBeInTheDocument();
    expect(container.querySelector("img, a, b")).toBeNull();
  });

  it("an ai-off service offers no Read", () => {
    show(groupAi("unread"), [], false);
    expect(screen.getByText("Not read yet")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("what the frame says about each item", () => {
  it("marks show each draft state", () => {
    const cases: [Parameters<typeof draft>[2], string, string[]][] = [
      [{ state: "approved" }, "Approved", []],
      [{ state: "saving" }, "Saving…", []],
      [{ state: "saved", homebox_url: "https://homebox.example.com/item/1" }, "Saved", ["Open in Homebox"]],
      [{ state: "skipped" }, "Skipped", []],
      [{ state: "save_failed", problem: "Homebox said no." }, "Didn't save", ["Homebox said no."]],
    ];
    for (const [over, mark, extra] of cases) {
      const { unmount, container } = render(<FrameResult ai={groupAi("done")} drafts={[draft(G, "Ladder", over)]} canRead onRead={() => {}} onHand={() => {}} />);
      expect(screen.getByText(mark)).toBeInTheDocument();
      for (const t of extra) expect(screen.getByText(t)).toBeInTheDocument();
      if (mark === "Skipped") expect(container.querySelector("[data-skipped]")).not.toBeNull();
      unmount();
    }
    render(<FrameResult ai={groupAi("done")} drafts={[draft(G, "Ladder", { state: "saved", homebox_url: "https://homebox.example.com/item/1" })]} canRead onRead={() => {}} onHand={() => {}} />);
    const link = screen.getByRole("link", { name: "Open in Homebox" });
    expect(link).toHaveAttribute("href", "https://homebox.example.com/item/1");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("an item still to decide has no state mark", () => {
    render(<FrameResult ai={groupAi("done")} drafts={[draft(G, "Ladder")]} canRead onRead={() => {}} onHand={() => {}} />);
    expect(screen.queryByLabelText("Where it stands")).not.toBeInTheDocument();
  });

  it("a saving item says why it waits", () => {
    show(groupAi("done"), [draft(G, "Washers", { state: "saving", problem: "Reconnect Homebox." })]);
    expect(screen.getByRole("status")).toHaveTextContent("Reconnect Homebox.");
  });
});
