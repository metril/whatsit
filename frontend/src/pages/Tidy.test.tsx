import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { fakeBackend } from "../test/backend.ts";
import { candidate, fakeTidy, tidy, tidyItem, TID } from "../test/tidy.ts";
import { isOff, renderApp, where } from "../test/utils.tsx";

const online = (v: boolean) => Object.defineProperty(navigator, "onLine", { configurable: true, get: () => v });
afterEach(() => online(true));

describe("the Tidy page", () => {
  it("nav has Tidy after Documents", async () => {
    fakeBackend();
    fakeTidy();
    renderApp("/tidy");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const names = within(nav).getAllByRole("link").map((a) => a.querySelector(".nav-full")?.textContent ?? a.textContent);
    expect(names.indexOf("Tidy")).toBe(names.indexOf("Documents") + 1);
    expect(names.indexOf("Tidy")).toBeGreaterThan(-1);
  });

  it("nav counts items that are ready to look at", async () => {
    fakeBackend();
    const f = fakeTidy();
    f.tidies = [tidy([tidyItem(1), tidyItem(2), tidyItem(3, { state: "saved" })])];
    renderApp("/tidy");
    expect(await screen.findByRole("link", { name: /Tidy, 2 ready/ })).toBeInTheDocument();
  });

  it("photos and places start off", async () => {
    fakeBackend();
    fakeTidy();
    renderApp("/tidy");
    expect(await screen.findByRole("checkbox", { name: "Look at photos too (costs more)" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Suggest places" })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "What's sent?" })).toBeInTheDocument();
  });

  it("preview ticks worst 25", async () => {
    fakeBackend();
    const f = fakeTidy();
    f.preview = Array.from({ length: 40 }, (_, i) => candidate(i + 1));
    const user = userEvent.setup();
    renderApp("/tidy");
    await user.click(await screen.findByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    expect(screen.getAllByRole("checkbox", { checked: true }).filter((c) => /Thing/.test(c.getAttribute("aria-label") ?? c.closest("label")?.textContent ?? ""))).toHaveLength(25);
    expect(screen.getByRole("checkbox", { name: /Thing 25\b/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Thing 26\b/ })).not.toBeChecked();
    expect(screen.getAllByText("No description").length).toBeGreaterThan(0);
  });

  it("starting opens the run and sends photos and places choices", async () => {
    fakeBackend();
    const f = fakeTidy([tidyItem(1, { state: "queued", suggestions: [], tags: [], place: null })]);
    f.preview = [candidate(1)];
    const user = userEvent.setup();
    renderApp("/tidy");
    await user.click(await screen.findByRole("checkbox", { name: "Suggest places" }));
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    await user.click(screen.getByRole("button", { name: "Suggest" }));
    await waitFor(() => expect(where().pathname).toBe(`/tidy/${TID}`));
    expect(f.calls.find((c) => c.path === "start")?.body).toEqual({ item_ids: ["i1"], photos: false, places: true });
  });

  it("lists earlier tidies", async () => {
    fakeBackend();
    const f = fakeTidy();
    f.tidies = [tidy([tidyItem(1), tidyItem(2, { state: "saved" })])];
    renderApp("/tidy");
    const date = new Date("2026-12-10T12:00:00Z").toLocaleDateString("en", { month: "short", day: "numeric" });
    const link = await screen.findByRole("link", { name: new RegExp(date) });
    expect(link).toHaveAttribute("href", `/tidy/${TID}`);
    expect(link).toHaveTextContent("1 ready");
  });

  it("paused and offline disable suggest", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    const f = fakeTidy();
    f.preview = [candidate(1)];
    const user = userEvent.setup();
    renderApp("/tidy");
    expect(await screen.findByText("The monthly AI limit is reached.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show items" }));
    await screen.findByText("Thing 1");
    expect(isOff(screen.getByRole("button", { name: "Suggest" }))).toBe(true);
    await user.click(screen.getByRole("button", { name: "Suggest" }));
    expect(f.calls.some((c) => c.path === "start")).toBe(false);
  });

  it("offline says so and disables the page", async () => {
    fakeBackend();
    fakeTidy();
    renderApp("/tidy");
    await screen.findByRole("button", { name: "Show items" });
    act(() => {
      online(false);
      window.dispatchEvent(new Event("offline"));
    });
    expect(await screen.findByText("Tidy needs a connection.")).toBeInTheDocument();
    expect(isOff(screen.getByRole("button", { name: "Show items" }))).toBe(true);
  });

  it("focus moves to the heading of the items", async () => {
    fakeBackend();
    const f = fakeTidy();
    f.preview = [candidate(1)];
    renderApp("/tidy");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Show items" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Items to tidy" })).toHaveFocus());
  });
});
