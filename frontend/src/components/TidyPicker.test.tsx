import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query.ts";
import { fakeBackend } from "../test/backend.ts";
import { CID, candidate, fakeTidy } from "../test/tidy.ts";
import { TidyPicker } from "./TidyPicker.tsx";

function setup(off = false) {
  const b = fakeBackend();
  b.places[CID] = [{ id: "g", name: "Garage", children: [] }];
  const f = fakeTidy();
  const onStarted = vi.fn();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <TidyPicker collectionId={CID} offline={off} paused={false} onStarted={onStarted} />
    </QueryClientProvider>,
  );
  return { f, onStarted, user: userEvent.setup() };
}
const body = (f: ReturnType<typeof fakeTidy>, path: string) => f.calls.filter((c) => c.path === path).at(-1)?.body;

describe("TidyPicker", () => {
  it("a place is asked for with include-inside on", async () => {
    const { f, user } = setup();
    f.preview = [candidate(1)];
    await user.click(screen.getByRole("radio", { name: "A place" }));
    await user.click(screen.getByRole("button", { name: "Choose a place" }));
    await user.click(await screen.findByRole("treeitem", { name: "Garage" }));
    await user.click(screen.getByRole("button", { name: "Use this place" }));
    expect(screen.getByRole("checkbox", { name: "Include places inside" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    expect(body(f, "preview")).toEqual({ place_id: "g", inside: true, q: null });
  });
  it("a total that is only a lower bound says at least", async () => {
    const { f, user } = setup();
    f.preview = [candidate(1)];
    f.total = 2500;
    f.capped = true;
    await user.click(screen.getByRole("radio", { name: "A search" }));
    await user.type(screen.getByRole("searchbox", { name: "Search" }), "drill");
    await user.click(screen.getByRole("button", { name: "Show items" }));
    expect(await screen.findByText(/At least 2500 match/)).toBeInTheDocument();
  });
  it("a search is sent as the search", async () => {
    const { f, user } = setup();
    f.preview = [candidate(1)];
    await user.click(screen.getByRole("radio", { name: "A search" }));
    await user.type(screen.getByRole("searchbox", { name: "Search" }), "drill");
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    expect(body(f, "preview")).toEqual({ place_id: null, inside: true, q: "drill" });
  });
  it("items can be unticked, and at 25 no more can be ticked", async () => {
    const { f, user } = setup();
    f.preview = Array.from({ length: 30 }, (_, i) => candidate(i + 1));
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    expect(screen.getByText("25 of 25 chosen")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Thing 26/ })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Thing 3\b/ }));
    expect(screen.getByText("24 of 25 chosen")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Thing 26/ })).toBeEnabled();
  });
  it("starts with what is ticked", async () => {
    const { f, onStarted, user } = setup();
    f.preview = [candidate(1), candidate(2)];
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    await user.click(screen.getByRole("checkbox", { name: /Thing 2/ }));
    await user.click(screen.getByRole("button", { name: "Suggest" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(body(f, "start")).toEqual({ item_ids: ["i1"], photos: false, places: false });
  });
});
