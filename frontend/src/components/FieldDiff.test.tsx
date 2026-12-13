import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FieldDiff } from "./FieldDiff.tsx";

const props = { id: "d", label: "Description", now: null, suggested: "A red toolbox", reason: "Seen in the photo", checked: false, onChange: () => {} };

describe("FieldDiff", () => {
  it("shows now and suggested, unticked, with the reason", () => {
    render(<FieldDiff {...props} />);
    expect(screen.getByRole("checkbox", { name: /Description/ })).not.toBeChecked();
    expect(screen.getByText("Now")).toBeInTheDocument();
    expect(screen.getByText("Nothing")).toBeInTheDocument();
    expect(screen.getByText("Suggested")).toBeInTheDocument();
    expect(screen.getByText("A red toolbox")).toBeInTheDocument();
    expect(screen.getByText("Seen in the photo")).toBeInTheDocument();
  });
  it("ticks with the keyboard", async () => {
    const onChange = vi.fn();
    render(<FieldDiff {...props} onChange={onChange} />);
    await userEvent.setup().tab();
    await userEvent.setup().keyboard(" ");
    expect(onChange).toHaveBeenCalledWith(true);
  });
  it("a changed field says so and cannot be ticked", () => {
    render(<FieldDiff {...props} changed />);
    expect(screen.getByText("Changed in Homebox")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Description/ })).toBeDisabled();
  });
});
