import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AdjustBox } from "./AdjustBox.tsx";

describe("the adjust box", () => {
  it("sends trimmed words and closes", async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(<AdjustBox onSend={onSend} />);
    await user.click(screen.getByRole("button", { name: "Adjust" }));
    expect(screen.getByRole("button", { name: "Send" })).toHaveAttribute("aria-disabled", "true");
    await user.type(screen.getByRole("textbox", { name: "Tell AI how to change it" }), "  Shorter  ");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(onSend).toHaveBeenCalledWith("Shorter");
    expect(await screen.findByRole("button", { name: "Adjust" })).toHaveFocus();
  });

  it("says a refusal and keeps the words", async () => {
    const user = userEvent.setup();
    render(<AdjustBox onSend={vi.fn().mockRejectedValue(new Error("Wait for this label to finish."))} />);
    await user.click(screen.getByRole("button", { name: "Adjust" }));
    await user.type(screen.getByRole("textbox", { name: "Tell AI how to change it" }), "Bigger");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait for this label to finish.");
    expect(screen.getByRole("textbox", { name: "Tell AI how to change it" })).toHaveValue("Bigger");
  });

  it("cancel puts focus back on Adjust", async () => {
    const user = userEvent.setup();
    render(<AdjustBox onSend={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Adjust" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Adjust" })).toHaveFocus();
  });
});
