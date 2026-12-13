import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { label, print } from "../test/labels.ts";
import { StickView } from "./StickView.tsx";

const three = [label(1, { photo_id: "p1" }), label(2, { photo_id: "p2" }), label(3, { photo_id: "p3" })];
const shown = () => screen.getByRole("heading", { level: 2 }).textContent;

describe("the stick view", () => {
  it("stick view follows print order", () => {
    const p = print({ state: "done", label_ids: ["l3", "l1", "l2"], printed_ids: ["l3", "l1", "l2"] });
    render(<StickView labels={three} print={p} onDone={vi.fn()} />);
    expect(shown()).toBe("Item 3");
    expect(screen.getByText("Label 1 of 3")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Item 3" })).toHaveAttribute("src", expect.stringContaining("/photos/p3/image"));
  });

  it("next and back by button swipe and key", async () => {
    const user = userEvent.setup();
    const p = print({ state: "done", label_ids: ["l1", "l2", "l3"], printed_ids: ["l1", "l2", "l3"] });
    const done = vi.fn();
    render(<StickView labels={three} print={p} onDone={done} />);
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(shown()).toBe("Item 2");
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(shown()).toBe("Item 1");
    expect(screen.getByRole("button", { name: "Back" })).toHaveAttribute("aria-disabled", "true");
    const stage = screen.getByTestId("stick-stage");
    fireEvent.touchStart(stage, { touches: [{ clientX: 300, clientY: 100 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 100, clientY: 110 }] });
    expect(shown()).toBe("Item 2");
    fireEvent.touchStart(stage, { touches: [{ clientX: 100, clientY: 100 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 300, clientY: 100 }] });
    expect(shown()).toBe("Item 1");
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(shown()).toBe("Item 3");
    expect(screen.getByRole("button", { name: "Next" })).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{ArrowLeft}");
    expect(shown()).toBe("Item 2");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(done).toHaveBeenCalled();
  });

  it("only printed labels shown after a partial print", () => {
    const p = print({ state: "failed", label_ids: ["l1", "l2", "l3"], printed_ids: ["l1", "l2"] });
    render(<StickView labels={three} print={p} onDone={vi.fn()} />);
    expect(screen.getByText("Label 1 of 2")).toBeInTheDocument();
  });

  it("shows those printed so far while printing", () => {
    const p = print({ state: "printing", label_ids: ["l1", "l2", "l3"], printed_ids: ["l1"] });
    render(<StickView labels={three} print={p} onDone={vi.fn()} />);
    expect(screen.getByText("Label 1 of 1")).toBeInTheDocument();
  });

  it("item without a photo shows its name", () => {
    const p = print({ state: "done", label_ids: ["l1"], printed_ids: ["l1"] });
    render(<StickView labels={[label(1)]} print={p} onDone={vi.fn()} />);
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getAllByText("Item 1").length).toBeGreaterThan(0);
  });
});
