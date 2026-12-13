import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client.ts";
import { AutoSaveSwitch } from "./AutoSaveSwitch.tsx";

const ASK = "Save sure items to Homebox by themselves, under your Homebox key? You can undo each one.";
const show = (auto: { by: string; at: string } | null, onSet = vi.fn().mockResolvedValue(undefined)) => {
  render(<MemoryRouter><AutoSaveSwitch auto={auto} onSet={onSet} /></MemoryRouter>);
  return onSet;
};

describe("the auto-save switch", () => {
  it("auto-save starts off and asks before turning on", async () => {
    const user = userEvent.setup();
    const onSet = show(null);
    const sw = screen.getByRole("switch", { name: "Auto-save" });
    expect(sw).toHaveAttribute("aria-checked", "false");
    await user.click(sw);
    expect(screen.getByRole("dialog")).toHaveTextContent(ASK);
    expect(onSet).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Turn on" }));
    expect(onSet).toHaveBeenCalledWith(true);
  });

  it("nothing saves when the switch is off", async () => {
    const user = userEvent.setup();
    const onSet = show(null);
    await user.click(screen.getByRole("switch", { name: "Auto-save" }));
    await user.click(screen.getByRole("button", { name: "Not now" }));
    expect(onSet).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Auto-save" })).toHaveFocus();
    expect(screen.queryByText(/Auto-save on/)).not.toBeInTheDocument();
  });

  it("on shows who and since, and turns off without asking", async () => {
    const user = userEvent.setup();
    const onSet = show({ by: "Ada", at: "2026-12-12T10:00:00Z" });
    expect(screen.getByText(/^Auto-save on · switched on by Ada/)).toBeInTheDocument();
    const sw = screen.getByRole("switch", { name: "Auto-save" });
    expect(sw).toHaveAttribute("aria-checked", "true");
    await user.click(sw);
    expect(onSet).toHaveBeenCalledWith(false);
  });

  it("says when Homebox needs reconnecting", async () => {
    const user = userEvent.setup();
    show(null, vi.fn().mockRejectedValue(new ApiError(409, "homebox_reconnect", "Homebox no longer accepts your key.")));
    await user.click(screen.getByRole("switch", { name: "Auto-save" }));
    await user.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Homebox no longer accepts your key.");
    expect(screen.getByRole("link", { name: "Reconnect Homebox" })).toBeInTheDocument();
  });
});
