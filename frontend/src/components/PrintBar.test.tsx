import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { label, print } from "../test/labels.ts";
import { isOff } from "../test/utils.tsx";
import { PrintBar } from "./PrintBar.tsx";

const tape = { width_mm: 12, family: "tze" as const };

describe("the print bar", () => {
  it("names the count and the tape", () => {
    render(<PrintBar labels={[label(1), label(2)]} tape={tape} print={null} onPrint={vi.fn()} onFit={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Print 2 labels" })).toBeInTheDocument();
    expect(screen.getByText("12 mm TZe tape")).toBeInTheDocument();
  });

  it("one label is singular", () => {
    render(<PrintBar labels={[label(1)]} tape={tape} print={null} onPrint={vi.fn()} onFit={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Print 1 label" })).toBeInTheDocument();
  });

  it("shows why a print failed", () => {
    render(<PrintBar labels={[label(1)]} tape={tape} print={print({ state: "failed", problem: "The label maker may have printed some of these. Check before printing again." })} onPrint={vi.fn()} onFit={vi.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("may have printed");
    expect(isOff(screen.getByRole("button", { name: "Print 1 label" }))).toBe(false);
  });

  it("is off with nothing ticked", async () => {
    const onPrint = vi.fn();
    const user = userEvent.setup();
    render(<PrintBar labels={[label(1, { picked: false })]} tape={tape} print={null} onPrint={onPrint} onFit={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Print 0 labels" }));
    expect(onPrint).not.toHaveBeenCalled();
  });
});
