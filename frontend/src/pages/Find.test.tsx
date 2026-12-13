import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Found } from "../api/types.ts";
import { fakeBackend } from "../test/backend.ts";
import { server } from "../test/server.ts";
import { isOff, renderApp } from "../test/utils.tsx";

const A = "c0000000-0000-4000-8000-000000000001";
const B = "c0000000-0000-4000-8000-000000000002";
const photo = () => new File([new Uint8Array([9, 8, 7])], "tool.jpg", { type: "image/jpeg" });
const result = (o: Partial<Found> = {}): Found => ({
  state: "found",
  looked_for: "red toolbox",
  results: [{ id: "i1", name: "Red toolbox", place: ["Garage", "Shelf A"], reason: "Same red lid.", likely: true, url: "https://example.com/i1" }],
  ...o,
});
const answer = (body: Found, status = 200) => server.use(http.post("/api/v1/collections/:cid/find", () => HttpResponse.json(body, { status })));
const pick = async (user: ReturnType<typeof userEvent.setup>) => user.upload(await screen.findByTestId("find-pick"), photo());
const online = (v: boolean) => Object.defineProperty(navigator, "onLine", { configurable: true, get: () => v });

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:test");
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => online(true));

describe("Find", () => {
  it("empty state offers take and pick", async () => {
    fakeBackend();
    renderApp("/find");
    expect(await screen.findByText(/Take or pick a photo of something you own/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take photo" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pick a photo" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "What's sent?" })).toBeInTheDocument();
  });

  it("one collection chosen without asking", async () => {
    fakeBackend();
    renderApp("/find");
    await screen.findByRole("button", { name: "Pick a photo" });
    expect(screen.queryByLabelText("Collection")).not.toBeInTheDocument();
  });

  it("picker remembers collection", async () => {
    const b = fakeBackend();
    b.collections = [{ id: A, name: "Home" }, { id: B, name: "Shed" }];
    const user = userEvent.setup();
    let cid = "";
    server.use(http.post("/api/v1/collections/:cid/find", ({ params }) => {
      cid = String(params.cid);
      return HttpResponse.json(result());
    }));
    const view = renderApp("/find");
    await user.selectOptions(await screen.findByLabelText("Collection"), B);
    expect(localStorage.getItem("whatsit.findCollection")).toBe(B);
    view.unmount();
    renderApp("/find");
    expect(await screen.findByLabelText("Collection")).toHaveValue(B);
    await pick(user);
    await screen.findByText("Garage › Shelf A");
    expect(cid).toBe(B);
  });

  it("shows place path first and likely chip", async () => {
    fakeBackend();
    answer(result());
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Garage › Shelf A")).toBeInTheDocument();
    expect(screen.getByText("Likely")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Find another" })).toBeInTheDocument();
  });

  it("find another clears and revokes the photo", async () => {
    fakeBackend();
    answer(result());
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    await user.click(await screen.findByRole("button", { name: "Find another" }));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test");
    expect(await screen.findByRole("button", { name: "Take photo" })).toBeInTheDocument();
  });

  it("place unknown when path empty", async () => {
    fakeBackend();
    answer(result({ results: [{ id: "i1", name: "Lamp", place: [], reason: "r", likely: false, url: null }] }));
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Place unknown")).toBeInTheDocument();
  });

  it("not found shows what was looked for", async () => {
    fakeBackend();
    answer(result({ state: "not_found", results: [] }));
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Not found in Home. It may not be catalogued yet.")).toBeInTheDocument();
    expect(screen.getByText("Looked for: red toolbox")).toBeInTheDocument();
  });

  it("nothing says to try a closer photo", async () => {
    fakeBackend();
    answer(result({ state: "nothing", looked_for: "", results: [] }));
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Couldn't tell what this is. Try a closer photo.")).toBeInTheDocument();
  });

  it("paused disables find with message", async () => {
    const b = fakeBackend();
    b.aiStatus.paused = { reason: "limit", message: "This month's AI limit is reached, so Find is paused until it's raised or the month ends." };
    renderApp("/find");
    expect(await screen.findByText(/AI limit is reached/)).toBeInTheDocument();
    await waitFor(() => expect(isOff(screen.getByRole("button", { name: "Pick a photo" }))).toBe(true));
    expect(isOff(screen.getByRole("button", { name: "Take photo" }))).toBe(true);
  });

  it("a passing pause leaves find on", async () => {
    const b = fakeBackend();
    b.aiStatus.paused = { reason: "unreachable", message: "The AI service can't be reached." };
    renderApp("/find");
    await screen.findByRole("button", { name: "What's sent?" });
    await waitFor(() => expect(isOff(screen.getByRole("button", { name: "Pick a photo" }))).toBe(false));
  });

  it("offline disables find", async () => {
    fakeBackend();
    online(false);
    renderApp("/find");
    expect(await screen.findByText("Find needs a connection.")).toBeInTheDocument();
    expect(isOff(screen.getByRole("button", { name: "Take photo" }))).toBe(true);
    expect(isOff(screen.getByRole("button", { name: "Pick a photo" }))).toBe(true);
    act(() => online(true));
  });

  it("failed request keeps photo for try again", async () => {
    fakeBackend();
    const user = userEvent.setup();
    let n = 0;
    server.use(http.post("/api/v1/collections/:cid/find", () =>
      n++ === 0 ? HttpResponse.json({ error: { code: "ai_failed", message: "AI couldn't look at this photo. Try again." } }, { status: 502 }) : HttpResponse.json(result())));
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("AI couldn't look at this photo. Try again.")).toBeInTheDocument();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Garage › Shelf A")).toBeInTheDocument();
    expect(n).toBe(2);
  });

  it("cancel aborts request", async () => {
    fakeBackend();
    const user = userEvent.setup();
    let aborted = false;
    server.use(http.post("/api/v1/collections/:cid/find", ({ request }) => new Promise(() => request.signal.addEventListener("abort", () => (aborted = true)))));
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Looking…")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(aborted).toBe(true));
    expect(await screen.findByRole("button", { name: "Take photo" })).toBeInTheDocument();
  });

  it("nav has Find after Home", async () => {
    fakeBackend();
    renderApp("/");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const names = Array.from(nav.querySelectorAll("a")).map((a) => a.textContent);
    expect(names.slice(0, 2)).toEqual(["Home", "Find"]);
  });

  it("focus follows each step", async () => {
    fakeBackend();
    const user = userEvent.setup();
    let n = 0;
    server.use(http.post("/api/v1/collections/:cid/find", () =>
      n++ === 0 ? HttpResponse.json({ error: { code: "ai_failed", message: "AI couldn't look at this photo. Try again." } }, { status: 502 }) : HttpResponse.json(result())));
    renderApp("/find");
    await pick(user);
    await screen.findByRole("heading", { name: "Find didn't work" });
    await waitFor(() => expect(screen.getByRole("heading", { name: "Find didn't work" })).toHaveFocus());
    await user.click(screen.getByRole("button", { name: "Try again" }));
    const where = await screen.findByRole("heading", { name: "Where it is" });
    await waitFor(() => expect(where).toHaveFocus());
    await user.click(screen.getByRole("button", { name: "Find another" }));
    const shutter = await screen.findByRole("button", { name: "Take photo" });
    await waitFor(() => expect(shutter).toHaveFocus());
  });

  it("focus goes to cancel while looking, then to take photo", async () => {
    fakeBackend();
    const user = userEvent.setup();
    server.use(http.post("/api/v1/collections/:cid/find", () => new Promise(() => {})));
    renderApp("/find");
    await pick(user);
    const cancel = await screen.findByRole("button", { name: "Cancel" });
    await waitFor(() => expect(cancel).toHaveFocus());
    await user.click(cancel);
    const shutter = await screen.findByRole("button", { name: "Take photo" });
    await waitFor(() => expect(shutter).toHaveFocus());
  });

  it("not found names the collection that was searched", async () => {
    const b = fakeBackend();
    b.collections = [{ id: A, name: "Home" }, { id: B, name: "Shed" }];
    answer(result({ state: "not_found", results: [] }));
    const user = userEvent.setup();
    renderApp("/find");
    await user.selectOptions(await screen.findByLabelText("Collection"), A);
    await pick(user);
    await screen.findByText("Not found in Home. It may not be catalogued yet.");
    expect(screen.getByLabelText("Collection")).toBeDisabled();
  });

  it("an empty found answer reads as not found", async () => {
    fakeBackend();
    answer(result({ results: [] }));
    const user = userEvent.setup();
    renderApp("/find");
    await pick(user);
    expect(await screen.findByText("Not found in Home. It may not be catalogued yet.")).toBeInTheDocument();
  });

  it("leaving mid-find aborts and frees the photo", async () => {
    fakeBackend();
    const user = userEvent.setup();
    let aborted = false;
    server.use(http.post("/api/v1/collections/:cid/find", ({ request }) => new Promise(() => request.signal.addEventListener("abort", () => (aborted = true)))));
    const view = renderApp("/find");
    await pick(user);
    await screen.findByText("Looking…");
    view.unmount();
    await waitFor(() => expect(aborted).toBe(true));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test");
  });
});
