import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client.ts";
import { fakeDrafts } from "../test/drafts.ts";
import { SID } from "../test/sessions.ts";
import { ItemPicker } from "./ItemPicker.tsx";

const hit = (id: string, name: string, place = "Garage") => ({ id, name, place, url: null });
const paths = (s: ReturnType<typeof fakeDrafts>) => s.calls.filter((c) => c.path.startsWith("items")).map((c) => c.path);

describe("the item picker", () => {
  it("item picker searches, quantity box starts unticked", async () => {
    const s = fakeDrafts();
    s.items = [hit("i1", "Claw hammer", "Garage › Shelf A"), hit("i2", "Club hammer"), hit("i3", "Spirit level")];
    const onPick = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(<ItemPicker search={(q, signal) => api.findItems(SID, q, signal)} quantity={4} onPick={onPick} onClose={() => {}} />);
    expect(screen.getByRole("group", { name: "Add to an item in Homebox" })).toBeInTheDocument();
    const box = screen.getByRole("checkbox", { name: "Add 4 to its quantity" });
    expect(box).not.toBeChecked();
    await user.type(screen.getByRole("searchbox", { name: "Search Homebox" }), "hammer");
    expect(paths(s)).toHaveLength(0); // typing alone waits 300 ms
    expect(await screen.findByRole("button", { name: /Claw hammer/ })).toHaveTextContent("Garage › Shelf A");
    expect(paths(s)).toEqual(["items hammer"]); // one search for what was typed, not one per key
    expect(screen.queryByText("Spirit level")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Club hammer/ }));
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id: "i2" }), false);
    await user.click(box);
    await user.click(screen.getByRole("button", { name: /Claw hammer/ }));
    expect(onPick).toHaveBeenLastCalledWith(expect.objectContaining({ id: "i1" }), true);
  });

  it("search box says notes are not matched", () => {
    render(<ItemPicker search={async () => []} onPick={vi.fn()} onClose={() => {}} />);
    expect(screen.getByRole("searchbox", { name: "Search Homebox" })).toHaveAccessibleDescription("Matches names and descriptions, not notes.");
  });

  it("says plainly when nothing matches, and shows a refusal as it is", async () => {
    const s = fakeDrafts();
    s.items = [hit("i1", "Claw hammer")];
    const onPick = vi.fn().mockRejectedValue(new Error("Saving this item has started. Finish saving, then change it there."));
    const user = userEvent.setup();
    render(<ItemPicker search={(q, signal) => api.findItems(SID, q, signal)} quantity={1} onPick={onPick} onClose={() => {}} />);
    await user.type(screen.getByRole("searchbox", { name: "Search Homebox" }), "zzz");
    expect(await screen.findByText("Nothing found")).toBeInTheDocument();
    await user.clear(screen.getByRole("searchbox", { name: "Search Homebox" }));
    await user.type(screen.getByRole("searchbox", { name: "Search Homebox" }), "claw");
    await user.click(await screen.findByRole("button", { name: /Claw hammer/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Saving this item has started. Finish saving, then change it there.");
    await waitFor(() => expect(screen.getByRole("button", { name: /Claw hammer/ })).not.toHaveAttribute("aria-disabled"));
  });
});
