import { describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createQueryClient } from "../api/query.ts";
import type { Place } from "../api/types.ts";
import { fakeBackend } from "../test/backend.ts";
import { server } from "../test/server.ts";
import { ancestorIds, childrenOf, pathOf, sameName, searchPlaces } from "../lib/places.ts";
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
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <PlacePicker collectionId={CID} value={value} onPick={onPick} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { b, onPick, onClose, client, user: userEvent.setup() };
}

const item = (name: string | RegExp) => screen.findByRole("treeitem", { name });
const placeGets = (b: ReturnType<typeof fakeBackend>) => b.count("GET", `/collections/${CID}/places`).length;

describe("places helpers", () => {
  it("builds paths and finds the same name anywhere", () => {
    expect(pathOf(tree(), "f")).toEqual(["Garage", "Shelf B", "Fasteners"]);
    expect(pathOf(tree(), "nope")).toEqual([]);
    expect(sameName(tree(), "  fasteners ")).toEqual([["Garage", "Shelf B", "Fasteners"]]);
    expect(sameName(tree(), "SHELF   b")).toEqual([["Garage", "Shelf B"]]);
    expect(sameName(tree(), "")).toEqual([]);
  });
  it("knows ancestors and children by id", () => {
    expect(ancestorIds(tree(), "f")).toEqual(["g", "sb"]);
    expect(ancestorIds(tree(), "a")).toEqual([]);
    expect(childrenOf(tree(), "g").map((p) => p.id)).toEqual(["sb", "sa"]);
    expect(childrenOf(tree(), null).map((p) => p.id)).toEqual(["g", "k", "a"]);
    expect(childrenOf(tree(), "nope")).toEqual([]);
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

describe("PlacePicker as a tree", () => {
  it("is a tree with levels, folds and one selected place", async () => {
    setup("sa");
    expect(await screen.findByRole("tree", { name: "Places" })).toBeInTheDocument();
    const garage = await item("Garage");
    expect(garage).toHaveAttribute("aria-level", "1");
    expect(garage).toHaveAttribute("aria-expanded", "true"); // the first level is open
    expect(await item("Shelf B")).toHaveAttribute("aria-level", "2");
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("treeitem", { name: "Shelf A" })).not.toHaveAttribute("aria-expanded");
    expect(screen.getByRole("treeitem", { name: "Shelf A" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("treeitem", { name: "Attic" })).toHaveAttribute("aria-selected", "false");
    expect(screen.queryByRole("treeitem", { name: "Fasteners" })).not.toBeInTheDocument();
    // one place in the tab order
    expect(document.querySelectorAll('[role="treeitem"][tabindex="0"]')).toHaveLength(1);
  });

  it("picks a place with the mouse", async () => {
    const { user, onPick } = setup();
    await user.click(await item("Shelf B"));
    await user.click(document.querySelector('[data-twist="sb"]')!); // the fold arrow
    await user.click(await item("Fasteners"));
    expect(screen.getByText("Garage › Shelf B › Fasteners")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use this place" }));
    expect(onPick).toHaveBeenCalledWith({ id: "f", path: ["Garage", "Shelf B", "Fasteners"] });
  });

  it("offers No place yet and does not pick before a place is chosen", async () => {
    const { user, onPick } = setup("g");
    await user.click(await screen.findByRole("button", { name: "No place yet" }));
    expect(onPick).toHaveBeenCalledWith(null);
  });

  it("does not pick before a place is chosen", async () => {
    const { user, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "Use this place" }));
    expect(onPick).not.toHaveBeenCalled();
  });

  it("walks the tree with the keyboard alone and uses the chosen place with Enter", async () => {
    const { user, onPick } = setup();
    await item("Garage");
    expect(screen.getByLabelText("Search places")).toHaveFocus();
    await user.tab(); // No place yet
    await user.tab(); // the list: one stop
    expect(screen.getByRole("treeitem", { name: "Garage" })).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveFocus();
    await user.keyboard("{ArrowRight}"); // opens it
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{ArrowRight}"); // into its first child
    expect(screen.getByRole("treeitem", { name: "Fasteners" })).toHaveFocus();
    await user.keyboard("{ArrowLeft}"); // up to the parent
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveFocus();
    await user.keyboard("{ArrowLeft}"); // folds it
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveAttribute("aria-expanded", "false");
    await user.keyboard("{End}");
    expect(screen.getByRole("treeitem", { name: "Attic" })).toHaveFocus();
    await user.keyboard("{Home}");
    expect(screen.getByRole("treeitem", { name: "Garage" })).toHaveFocus();
    await user.keyboard("{ArrowUp}"); // nothing above
    expect(screen.getByRole("treeitem", { name: "Garage" })).toHaveFocus();
    await user.keyboard("{ArrowDown}{ArrowDown}{Enter}"); // Shelf A is chosen, not yet used
    expect(screen.getByRole("treeitem", { name: "Shelf A" })).toHaveAttribute("aria-selected", "true");
    expect(onPick).not.toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(onPick).toHaveBeenCalledWith({ id: "sa", path: ["Garage", "Shelf A"] });
  });

  it("puts the cursor in the search box once the places have loaded", async () => {
    setup();
    await item("Garage");
    expect(screen.getByLabelText("Search places")).toHaveFocus();
  });

  it("moves focus without letting the browser scroll to a tall parent, then scrolls to its line", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const focus = vi.spyOn(HTMLElement.prototype, "focus");
    const { user } = setup();
    await item("Garage");
    await user.tab();
    await user.tab(); // the list, on Garage (which has its children open below it)
    focus.mockClear();
    scroll.mockClear();
    await user.keyboard("{ArrowDown}{ArrowUp}");
    const garage = screen.getByRole("treeitem", { name: "Garage" });
    const arrivals = focus.mock.calls.filter((_, i) => focus.mock.contexts[i] === garage);
    expect(arrivals.at(-1)?.[0]).toEqual({ preventScroll: true });
    expect(scroll.mock.contexts.at(-1)).toBe(garage.querySelector(":scope > .picker-row"));
    expect(scroll.mock.calls.at(-1)?.[0]).toEqual({ block: "nearest" });
    focus.mockRestore();
  });

  it("leaves the list with one Tab", async () => {
    const { user } = setup();
    await item("Garage");
    await user.tab(); // No place yet
    await user.tab(); // the list
    expect(screen.getByRole("treeitem", { name: "Garage" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "New place here" })).toHaveFocus();
  });

  it("enters the list from search with ArrowDown and picks a hit", async () => {
    const { user, onPick } = setup();
    await item("Garage");
    await user.type(screen.getByLabelText("Search places"), "fast");
    await user.keyboard("{ArrowDown}");
    expect(await screen.findByRole("option", { name: /Fasteners/ })).toHaveFocus();
    expect(screen.getByRole("option", { name: /Fasteners/ })).toHaveTextContent("Garage › Shelf B");
    await user.keyboard("{Enter}{Enter}");
    expect(onPick).toHaveBeenCalledWith({ id: "f", path: ["Garage", "Shelf B", "Fasteners"] });
  });

  it("search matches any part of the path and says how many", async () => {
    const { user } = setup();
    await user.type(await screen.findByLabelText("Search places"), "shelf");
    expect(await screen.findAllByRole("option")).toHaveLength(3);
    expect(screen.getByText("3 places match.")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Search places"));
    await user.type(screen.getByLabelText("Search places"), "zzz");
    expect(await screen.findByText(/No place matches/)).toBeInTheDocument();
  });

  it("closes on Escape", async () => {
    const { user, onClose } = setup();
    await item("Garage");
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("opens with the current place's parents open and scrolls to it", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    setup("f");
    const fasteners = await item("Fasteners");
    expect(fasteners).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("treeitem", { name: "Shelf B" })).toHaveAttribute("aria-expanded", "true");
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    // the line itself, not the whole item with everything folded open below it
    expect(scroll.mock.contexts.at(-1)).toBe(fasteners.querySelector(".picker-row"));
  });

  it("does not raise a phone's keyboard on a later opening either", async () => {
    window.matchMedia = ((q: string) => ({ matches: false, media: q })) as typeof window.matchMedia; // a finger, no mouse
    const b = fakeBackend();
    b.places[CID] = tree();
    const client = createQueryClient();
    const open = () =>
      render(
        <QueryClientProvider client={client}>
          <PlacePicker collectionId={CID} value={null} onPick={vi.fn()} onClose={vi.fn()} />
        </QueryClientProvider>,
      );
    const first = open();
    await item("Garage");
    expect(screen.getByLabelText("Search places")).not.toHaveFocus();
    first.unmount();
    open(); // the places are already cached, so they show at once
    await item("Garage");
    expect(screen.getByLabelText("Search places")).not.toHaveFocus();
    delete (window as { matchMedia?: unknown }).matchMedia;
  });

  it("copes with 3,000 places and shows only the first 100 hits", async () => {
    const many = Array.from({ length: 3000 }, (_, i) => place(`p${i}`, `Bin ${i}`));
    const { user } = setup(null, many);
    // Role queries over thousands of rows are slow in jsdom, so look rows up by id.
    const row = (id: string) => document.querySelector(`[data-id="${id}"]`);
    await waitFor(() => expect(row("p0")).not.toBeNull());
    // Tab and pointer clicks ask jsdom for the style of every row, which takes minutes at this size.
    act(() => (row("p0") as HTMLElement).focus());
    await user.keyboard("{End}");
    expect(row("p2999")).toHaveFocus();
    await user.keyboard("{Home}");
    expect(row("p0")).toHaveFocus();
    act(() => (document.querySelector("input[type=search]") as HTMLElement).focus()); // label queries and clicks are slow here
    await user.paste("bin");
    await waitFor(() => expect(document.querySelectorAll('[role="option"]')).toHaveLength(100));
    expect(screen.getByText("Showing 100 of 3000. Keep typing to narrow it.")).toBeInTheDocument();
  }, 30_000);
});

describe("PlacePicker new places", () => {
  it("creates a place under the chosen one and picks it", async () => {
    const { user, b, onPick } = setup();
    await user.click(await item("Kitchen"));
    await user.click(screen.getByRole("button", { name: "New place here" }));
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

  it("sends Create once however often it is pressed", async () => {
    const { user, b } = setup();
    const release = b.hold("POST /places");
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    await user.keyboard("{Enter}{Enter}");
    await user.click(screen.getByRole("button", { name: /Creating/ }));
    release();
    await waitFor(() => expect(b.count("POST", `/collections/${CID}/places`).length).toBeGreaterThan(0));
    expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(1);
  });

  it("picks at once on success and refreshes the tree without waiting", async () => {
    const { user, b, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    const release = b.hold("GET /places"); // the refresh is slow
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(onPick).toHaveBeenCalled());
    release();
  });

  it("can be pressed again at once after a failure, without waiting for the reload", async () => {
    const { user, b } = setup();
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    b.placeError = { status: 503, code: "homebox_unavailable", message: "Homebox could not be reached." };
    const release = b.hold("GET /places"); // the reload after the failure is slow
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be reached");
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(2));
    release();
  });

  it("refreshes the tree when creating fails, so a place that exists can be found", async () => {
    const { user, b, onPick } = setup();
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shed");
    const before = placeGets(b);
    b.placeError = { status: 409, code: "place_exists", message: "Shed already exists there." };
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Shed already exists there.");
    await waitFor(() => expect(placeGets(b)).toBe(before + 1));
    expect(onPick).not.toHaveBeenCalled();
  });

  it("warns about the same name elsewhere but allows it", async () => {
    const { user, b, onPick } = setup();
    await user.click(await item("Kitchen"));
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
    await user.click(await item("Garage"));
    await user.click(screen.getByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "shelf  a");
    expect(screen.getByRole("alert")).toHaveTextContent("Shelf A is already in this place.");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(0);
  });

  it("tells parents apart by id, not by their names", async () => {
    const twins = [place("g1", "Garage", [place("s1", "Shelf")]), place("g2", "Garage", [place("s2", "Bench")])];
    const { user, b } = setup(null, twins);
    const garages = await screen.findAllByRole("treeitem", { name: "Garage" });
    await user.click(garages[1]); // the second Garage has no Shelf
    await user.click(screen.getByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Shelf");
    expect(screen.queryByText(/is already in this place/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(b.count("POST", `/collections/${CID}/places`)).toHaveLength(1));
  });

  it("returns focus to New place here when you go Back", async () => {
    const { user } = setup();
    await user.click(await screen.findByRole("button", { name: "New place here" }));
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("button", { name: "New place here" })).toHaveFocus();
  });

  it("will not add below the last level Homebox shows", async () => {
    let node = place("l11", "L11");
    for (let i = 10; i >= 1; i--) node = place(`l${i}`, `L${i}`, [node]);
    const { user, b } = setup("l11", [node]);
    await item("L11");
    await user.click(screen.getByRole("button", { name: "New place here" }));
    await user.type(screen.getByLabelText("Name of the new place"), "Deeper");
    expect(screen.getByText(/only 11 levels deep/)).toBeInTheDocument();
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

  it("keeps the places and offers Retry when a reload fails", async () => {
    const { user, client } = setup();
    await item("Garage");
    server.use(http.get("/api/v1/collections/:cid/places", () => HttpResponse.json({ error: { code: "x", message: "Homebox is down." } }, { status: 503 })));
    await client.invalidateQueries({ queryKey: ["places", CID] });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Homebox is down.");
    expect(screen.getByRole("treeitem", { name: "Garage" })).toBeInTheDocument();
    // the message sits above the search box, in the flow, not drawn over the list
    expect(alert.closest(".problem")?.compareDocumentPosition(screen.getByLabelText("Search places"))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    void user;
  });
});
