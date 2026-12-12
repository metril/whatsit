import { describe, expect, it } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { createQueryClient } from "../api/query.ts";
import { outbox } from "../capture/outbox.ts";
import { person } from "../capture/person.ts";
import { admin, fakeBackend } from "../test/backend.ts";
import { fakeUploads, shot } from "../test/uploads.ts";
import { renderApp } from "../test/utils.tsx";
import { OutboxBar } from "./OutboxBar.tsx";

function bar() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <OutboxBar />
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
});
