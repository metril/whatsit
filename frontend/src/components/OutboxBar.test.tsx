import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { createQueryClient } from "../api/query.ts";
import { outbox } from "../capture/outbox.ts";
import { person } from "../capture/person.ts";
import { admin, fakeBackend } from "../test/backend.ts";
import { server } from "../test/server.ts";
import { fakeUploads, shot } from "../test/uploads.ts";
import { renderApp } from "../test/utils.tsx";
import { OutboxBar } from "./OutboxBar.tsx";

function bar() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <OutboxBar me={admin.id} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("OutboxBar", () => {
  it("says how many photos are still on the phone", async () => {
    person.remember(admin);
    for (let i = 0; i < 2; i++) await outbox.keep(shot({ owner: admin.id }));
    bar();
    expect(await screen.findByText("2 photos still on this phone")).toBeInTheDocument();
  });

  it("another person's photos are counted, not shown", async () => {
    person.remember(admin);
    for (let i = 0; i < 3; i++) await outbox.keep(shot({ owner: 9, ownerName: "Hana" }));
    bar();
    expect(await screen.findByText("3 photos belong to Hana. They'll upload when Hana signs in.")).toBeInTheDocument();
    expect(screen.queryByText(/still on this phone/)).not.toBeInTheDocument();
  });

  it("a refused photo stays until the person decides and does not hold up the rest", async () => {
    person.remember(admin);
    const bad = shot({ owner: admin.id, state: "refused", reason: "photo_too_large" });
    await outbox.keep(bad);
    await outbox.keep(shot({ owner: admin.id }));
    const user = userEvent.setup();
    bar();
    expect(await screen.findByText(/This photo is over 50 MB/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save to phone" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(await outbox.take(bad.id)).toBeDefined(); // asking is not removing
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(async () => expect(await outbox.take(bad.id)).toBeUndefined());
    expect((await outbox.meta()).length).toBe(1);
  });

  it("no access offers another collection and loses nothing", async () => {
    const b = fakeBackend();
    b.collections = [{ id: "c0000000-0000-4000-8000-000000000001", name: "Home" }, { id: "c0000000-0000-4000-8000-000000000002", name: "Shed" }];
    person.remember(admin);
    const x = shot({ owner: admin.id, state: "refused", reason: "no_access" });
    await outbox.keep(x);
    const user = userEvent.setup();
    bar();
    await screen.findByRole("option", { name: "Shed" });
    await user.selectOptions(screen.getByRole("combobox", { name: "Collection" }), "Shed");
    await user.click(screen.getByRole("button", { name: "Send there" }));
    await waitFor(async () => expect((await outbox.meta())[0].state).toBe("waiting"));
    const [m] = await outbox.meta();
    expect(m.collectionId).toBe("c0000000-0000-4000-8000-000000000002");
    expect(m.sessionId).not.toBe(x.sessionId);
  });

  it("signing out warns and keeps the photos", async () => {
    const b = fakeBackend();
    const s = fakeUploads(admin.id);
    s.offline = true; // nothing can be sent
    await outbox.keep(shot({ owner: admin.id }));
    const user = userEvent.setup();
    renderApp("/");
    await screen.findByText("1 photo still on this phone");
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByText("1 photo hasn't uploaded. They stay on this phone until you sign in again.")).toBeInTheDocument();
    expect(b.count("POST", "/auth/logout")).toHaveLength(0);
    s.me = null; // the server will say signed out once it has signed them out
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(b.count("POST", "/auth/logout")).toHaveLength(1));
    await waitFor(() => expect(person.recall()).toBeNull());
    expect((await outbox.meta()).length).toBe(1);
  });

  it("refused photos are not 'sending now', and can be tried again", async () => {
    await outbox.keep(shot({ owner: admin.id, state: "refused", reason: "photo_too_large" }));
    const user = userEvent.setup();
    bar();
    await screen.findByText("1 photo still on this phone");
    expect(screen.queryByText("Sending now.")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(async () => expect((await outbox.meta())[0].state).toBe("waiting"));
    expect(await screen.findByText("Sending now.")).toBeInTheDocument();
  });

  it("no access with collections that won't load still lets the person retry, save or remove", async () => {
    server.use(http.get("/api/v1/collections", () => HttpResponse.json({ error: { code: "x", message: "x" } }, { status: 500 })));
    const x = shot({ owner: admin.id, state: "refused", reason: "no_access" });
    await outbox.keep(x);
    const user = userEvent.setup();
    bar();
    expect(await screen.findByText("The collections couldn't be loaded.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save to phone" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(async () => expect(await outbox.take(x.id)).toBeUndefined());
  });

  it("no access with no collection to choose says so", async () => {
    fakeBackend().collections = [];
    await outbox.keep(shot({ owner: admin.id, state: "refused", reason: "no_access" }));
    bar();
    expect(await screen.findByText("There is no collection to choose. The photos stay here.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save to phone" })).toBeInTheDocument();
  });

  it("never claims a photo was saved, keeps the warning, and fails when the photo is gone", async () => {
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const x = shot({ owner: admin.id, state: "refused", reason: "photo_too_large" });
    await outbox.keep(x);
    const user = userEvent.setup();
    bar();
    await user.click(await screen.findByRole("button", { name: "Save to phone" }));
    expect(await screen.findByText(/Check your downloads/)).toBeInTheDocument();
    expect(screen.queryByText(/Saved to your downloads/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(within(screen.getByRole("dialog")).getByText(/Save to phone first/)).toBeInTheDocument();
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Keep it" }));
    vi.spyOn(outbox, "take").mockResolvedValue(undefined); // the row is not there
    await user.click(screen.getByRole("button", { name: "Save to phone" }));
    expect(await screen.findByText("Couldn't save it. It is still on this phone.")).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  async function breakDatabase() {
    await new Promise<void>((resolve, reject) => {
      const r = indexedDB.open("whatsit", 2); // a newer database than this page can open
      r.onsuccess = () => {
        r.result.close();
        resolve();
      };
      r.onerror = () => reject(r.error);
    });
  }

  it("a database that can't be opened is said out loud, not shown as no photos", async () => {
    await breakDatabase();
    bar();
    expect(await screen.findByText(/isn't keeping photos for later/)).toBeInTheDocument();
  });

  it("signing out warns when the phone's storage can't be read", async () => {
    fakeBackend();
    fakeUploads(admin.id);
    await breakDatabase();
    const user = userEvent.setup();
    renderApp("/");
    await screen.findByText(/isn't keeping photos for later/);
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await within(screen.getByRole("dialog")).findByText(/storage can't be read/)).toBeInTheDocument();
  });

  it("the count is not announced for every photo, but all-sent is", async () => {
    const list = [shot({ owner: admin.id }), shot({ owner: admin.id }), shot({ owner: admin.id })];
    for (const x of list) await outbox.keep(x);
    bar();
    await screen.findByText("3 photos still on this phone");
    const live = screen.getByRole("status");
    expect(live).not.toHaveTextContent(/photos? still/);
    const before = live.textContent;
    await outbox.remove(list[0].id);
    await screen.findByText("2 photos still on this phone");
    expect(screen.getByRole("status").textContent).toBe(before);
    await outbox.remove(list[1].id);
    await outbox.remove(list[2].id);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("All photos sent."));
  });

  it("counts the signed-in person's photos even when the phone can't remember who signed in", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    person.remember(admin);
    await outbox.keep(shot({ owner: admin.id, ownerName: admin.name }));
    bar();
    expect(await screen.findByText("1 photo still on this phone")).toBeInTheDocument();
    expect(screen.queryByText(/belong/)).not.toBeInTheDocument();
    setItem.mockRestore();
  });

  it("lets go of the online listener when it goes away", () => {
    const off = vi.spyOn(window, "removeEventListener");
    const on = vi.spyOn(window, "addEventListener");
    const { unmount } = bar();
    unmount();
    const added = on.mock.calls.filter(([t]) => t === "online").map(([, f]) => f);
    const removed = off.mock.calls.filter(([t]) => t === "online").map(([, f]) => f);
    expect(added.length).toBeGreaterThan(0);
    for (const f of added) expect(removed).toContain(f);
    vi.restoreAllMocks();
  });

  it("says 'belongs' for one photo, and tells two people with one name apart", async () => {
    await outbox.keep(shot({ owner: 8, ownerName: "Hana" }));
    await outbox.keep(shot({ owner: 9, ownerName: "Hana" }));
    await outbox.keep(shot({ owner: 9, ownerName: "Hana" }));
    bar();
    expect(await screen.findByText("1 photo belongs to Hana. It'll upload when Hana signs in.")).toBeInTheDocument();
    expect(screen.getByText("2 photos belong to Hana. They'll upload when Hana signs in.")).toBeInTheDocument();
  });

  it("says so when Try again can't write", async () => {
    await outbox.keep(shot({ owner: admin.id, state: "refused", reason: "photo_too_large" }));
    vi.spyOn(outbox, "retry").mockRejectedValue(new Error("db"));
    const user = userEvent.setup();
    bar();
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Couldn't try again. It is still on this phone.")).toBeInTheDocument();
    vi.restoreAllMocks();
  });
});
