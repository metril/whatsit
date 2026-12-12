import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { createQueryClient } from "../api/query.ts";
import type { Place } from "../api/types.ts";
import { fakeBackend } from "../test/backend.ts";
import { pathOf, sameName, searchPlaces } from "../lib/places.ts";
import { PlacePicker } from "./PlacePicker.tsx";

const CID = "c0000000-0000-4000-8000-000000000001";
const place = (id: string, name: string, children: Place[] = []): Place => ({ id, name, children });

const tree = (): Place[] => [
  place("g", "Garage", [place("sb", "Shelf B", [place("f", "Fasteners")]), place("sa", "Shelf A")]),
  place("k", "Kitchen", [place("d", "Drawer")]),
  place("a", "Attic"),
];

function setup(value: string | null = null, places: Place[] = tree()) {
  const b = fakeBackend();
  b.places[CID] = places;
  const onPick = vi.fn();
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <PlacePicker collectionId={CID} value={value} onPick={onPick} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { b, onPick, onClose, user: userEvent.setup() };
}

describe("places helpers", () => {
  it("builds paths and finds the same name anywhere", () => {
    expect(pathOf(tree(), "f")).toEqual(["Garage", "Shelf B", "Fasteners"]);
    expect(pathOf(tree(), "nope")).toEqual([]);
    expect(sameName(tree(), "  fasteners ")).toEqual([["Garage", "Shelf B", "Fasteners"]]);
    expect(sameName(tree(), "SHELF   b")).toEqual([["Garage", "Shelf B"]]);
    expect(sameName(tree(), "")).toEqual([]);
  });
  it("search matches any part of the path", () => {
    const hits = (q: string) => searchPlaces(tree(), q).map((p) => p.id);
    expect(hits("shelf b fast")).toEqual(["f"]);
    expect(hits("GARAGE")).toEqual(["g", "sb", "f", "sa"]);
    expect(hits("fast › garage")).toEqual(["f"]); // words in any order, any level
    expect(hits("zzz")).toEqual([]);
    expect(hits("  ")).toEqual([]);
  });
});

describe("PlacePicker", () => {
  it("opens the first level and picks a place", async () => {
    const { user, onPick } = setup();
    expect(await screen.findByRole("button", { name: "Garage" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Shelf B" })).toBeInTheDocument(); // first level is open
    expect(screen.queryByRole("button", { name: "Fasteners" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Expand Shelf B" }));
    await user.click(screen.getByRole("button", { name: "Fasteners" }));
    expect(screen.getByText("Garage › Shelf B › Fasteners")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use this place" }));
    expect(onPick).toHaveBeenCalledWith({ id: "f", path: ["Garage", "Shelf B", "Fasteners"] });
  });

  it("offers No place yet", async () => {
    const { user, onPick } = setup("g");
    await user.click(await screen.findByRole("button", { name: "No place yet" }));
    expect(onPick).toHaveBeenCalledWith(null);
  });

  it("does not pick before a place is chosen", async () => {
    const { user, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "Use this place" }));
    expect(onPick).not.toHaveBeenCalled();
  });

  it("search matches any part of the path", async () => {
    const { user } = setup();
    await user.type(await screen.findByLabelText("Search places"), "shelf b fast");
    const hit = await screen.findByRole("button", { name: /Fasteners/ });
    expect(hit).toHaveTextContent("Garage › Shelf B");
    expect(screen.queryByRole("button", { name: /Kitchen/ })).not.toBeInTheDocument();
    await user.clear(screen.getByLabelText("Search places"));
    await user.type(screen.getByLabelText("Search places"), "zzz");
    expect(await screen.findByText(/No place matches/)).toBeInTheDocument();
  });

  it("picks with the keyboard alone", async () => {
    const { user, onPick } = setup();
    await screen.findByRole("button", { name: "Garage" });
    await user.tab();
    expect(screen.getByLabelText("Search places")).toHaveFocus();
    await user.keyboard("fast{ArrowDown}");
    expect(screen.getByRole("button", { name: /Fasteners/ })).toHaveFocus();
    await user.keyboard("{Enter}");
    const use = screen.getByRole("button", { name: "Use this place" });
    for (let i = 0; i < 4 && document.activeElement !== use; i++) await user.tab();
    expect(use).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(onPick).toHaveBeenCalledWith({ id: "f", path: ["Garage", "Shelf B", "Fasteners"] });
  });

  it("closes on Escape", async () => {
    const { user, onClose } = setup();
    await screen.findByRole("button", { name: "Garage" });
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("creates a place under the chosen one and picks it", async () => {
    const { user, b, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "Kitchen" }));
    await user.click(screen.getByRole("button", { name: "New place here" }));
    expect(screen.getByText("Kitchen")).toBeInTheDocument(); // shows where it will go
    expect(screen.getByText(/It will go in/)).toHaveTextContent("It will go in Kitchen.");
    await user.type(screen.getByLabelText("Name of the new place"), "  Pantry ");
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(onPick).toHaveBeenCalledWith({ id: expect.any(String), path: ["Kitchen", "Pantry"] }));
    expect(b.count("POST", `/collections/${CID}/places`)[0].body).toEqual({ name: "Pantry", parent_id: "k" });
  });

  it("creates at the top level when nothing is chosen", async () => {
    const { user, b } = setup();
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    expect(screen.getByText("It will go at the top level.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(1));
    expect(b.count("POST", `/collections/${CID}/places`)[0].body).toEqual({ name: "Shed", parent_id: null });
  });

  it("warns about the same name elsewhere but allows it", async () => {
    const { user, b, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "Kitchen" }));
    await user.click(screen.getByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "fasteners");
    expect(screen.getByText(/You already have a Fasteners in Garage › Shelf B/)).toBeInTheDocument();
    const create = screen.getByRole("button", { name: "Create" });
    expect(create).not.toHaveAttribute("aria-disabled", "true");
    await user.click(create);
    await waitFor(() => expect(onPick).toHaveBeenCalled());
    expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(1);
  });

  it("does not offer the same name under the same parent", async () => {
    const { user, b } = setup();
    await user.click(await screen.findByRole("button", { name: "Garage" }));
    await user.click(screen.getByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "shelf  a");
    expect(screen.getByRole("alert")).toHaveTextContent("Shelf A is already in this place.");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(0);
  });

  it("shows the server's reason when creating fails", async () => {
    const { user, b, onPick } = setup();
    b.placeError = { status: 409, code: "no_place_type", message: "Homebox has no location type in this collection. Add one there first." };
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add one there first.");
    expect(onPick).not.toHaveBeenCalled();
  });

  it("shows an empty collection", async () => {
    setup(null, []);
    expect(await screen.findByText(/no places yet/)).toBeInTheDocument();
    expect(within(document.body).getByRole("button", { name: "New place here" })).toBeInTheDocument();
  });
});
