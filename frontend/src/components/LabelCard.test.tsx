import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { label } from "../test/labels.ts";
import { LabelCard } from "./LabelCard.tsx";

const fns = () => ({ onPick: vi.fn().mockResolvedValue(undefined), onAdjust: vi.fn().mockResolvedValue(undefined), onRetry: vi.fn().mockResolvedValue(undefined) });

describe("a label card", () => {
  it("shows the preview with the lines as its alt text, and the kind in words", () => {
    render(<LabelCard label={label(1, { kind: "name_qr", lines: ["Shelf", "Garage"] })} {...fns()} />);
    expect(screen.getByRole("img")).toHaveAttribute("alt", "Shelf, Garage");
    expect(screen.getByText("Name and QR")).toBeInTheDocument();
  });

  it("a ready label shows the note about a small QR code", () => {
    render(<LabelCard label={label(1, { warnings: ["The QR code may be hard to scan on 12 mm tape."] })} {...fns()} />);
    expect(screen.getByText("The QR code may be hard to scan on 12 mm tape.")).toBeInTheDocument();
    expect(screen.getByRole("img")).toBeInTheDocument();
  });

  it("a failed label shows its problem and Try again", async () => {
    const f = fns();
    const user = userEvent.setup();
    render(<LabelCard label={label(1, { state: "failed", problem: "Too long." })} {...f} />);
    expect(screen.getByText("Too long.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(f.onRetry).toHaveBeenCalled();
  });

  it("the tick sends the opposite of what it is", async () => {
    const f = fns();
    const user = userEvent.setup();
    render(<LabelCard label={label(1)} {...f} />);
    await user.click(screen.getByRole("checkbox", { name: /Item 1/ }));
    expect(f.onPick).toHaveBeenCalledWith(false);
  });

  it("says who printed it", () => {
    render(<LabelCard label={label(1, { printed: { by: "Ada", at: "2026-12-12T10:00:00Z" } })} {...fns()} />);
    expect(screen.getByText("Printed by Ada")).toBeInTheDocument();
  });

  it("the tick keeps focus while a pick is in flight", async () => {
    let done = () => {};
    const onPick = vi.fn(() => new Promise<void>((r) => (done = r)));
    const user = userEvent.setup();
    render(<LabelCard label={label(1)} {...fns()} onPick={onPick} />);
    const tick = screen.getByRole("checkbox", { name: /Item 1/ });
    await user.click(tick);
    expect(tick).toHaveFocus();
    expect(tick).toHaveAttribute("aria-disabled", "true");
    await user.click(tick);
    expect(onPick).toHaveBeenCalledTimes(1);
    done();
  });
});
