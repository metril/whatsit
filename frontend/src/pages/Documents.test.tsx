import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { docPoll } from "../api/query.ts";
import { http, HttpResponse } from "msw";
import { server } from "../test/server.ts";
import { fakeBackend } from "../test/backend.ts";
import { choices, fakeDocs, line, receipt, RID } from "../test/documents.ts";
import { renderApp } from "../test/utils.tsx";

beforeEach(() => {
  docPoll.ms = 3_600_000;
  const b = fakeBackend();
  b.connections.paperless = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
});
afterEach(() => {
  docPoll.ms = 5000;
});

describe("the documents page", () => {
  it("off says choose tags first", async () => {
    const f = fakeDocs();
    f.choices = choices({ tag_ids: [], type_ids: [] });
    renderApp("/documents");
    expect(await screen.findByText("Matching is off until you choose Paperless tags or types.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Connections" })).toHaveAttribute("href", "/connections");
    expect(screen.queryByRole("button", { name: "Check now" })).not.toBeInTheDocument();
  });

  it("list shows matched counts", async () => {
    fakeDocs([
      receipt({ lines: [line(1), line(2), line(3, { item: null })] }),
      receipt({ id: "r2", title: "Old invoice", created: "2026-10-01", sender: null, lines: [line(1, { item: null })] }),
    ]);
    renderApp("/documents");
    const first = await screen.findByRole("link", { name: "Hardware store" });
    expect(first).toHaveAttribute("href", `/documents/${RID}`);
    expect(screen.getByText("2 of 3 lines matched")).toBeInTheDocument();
    expect(screen.getByText("0 of 1 line matched")).toBeInTheDocument();
    expect(screen.getAllByText(/Tool Shop/).length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: /Documents, 2 ready/ })).toBeInTheDocument();
  });

  it("Check now asks the server", async () => {
    const f = fakeDocs([receipt()]);
    renderApp("/documents");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Check now" }));
    await waitFor(() => expect(f.calls.some((c) => c.path === "check")).toBe(true));
    expect(await screen.findByRole("button", { name: "Checking…" })).toBeInTheDocument();
  });

  it("Check now says why it can't", async () => {
    const f = fakeDocs([receipt()]);
    f.checkFails = { status: 409, code: "needs_reconnect", message: "Paperless no longer accepts your key." };
    renderApp("/documents");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Check now" }));
    expect(await screen.findByText("Paperless no longer accepts your key.")).toBeInTheDocument();
  });

  it("shows an empty state and a failed load with Retry", async () => {
    const f = fakeDocs();
    f.listFails = true;
    renderApp("/documents");
    expect(await screen.findByText("The list is unavailable.")).toBeInTheDocument();
    f.listFails = false;
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Nothing to look at yet. New documents show up here after a check.")).toBeInTheDocument();
  });

  it("says when Paperless can't be reached", async () => {
    const f = fakeDocs([receipt()]);
    f.choices = choices({ unreachable: true });
    renderApp("/documents");
    expect(await screen.findByText(/Paperless can't be reached just now/)).toBeInTheDocument();
    expect(within(screen.getByRole("main")).getByRole("link", { name: "Hardware store" })).toBeInTheDocument();
  });

  it("queued receipts say why AI is paused, and failed ones show their problem", async () => {
    const b = fakeBackend();
    b.connections.paperless = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    b.aiStatus = { ...b.aiStatus, on: true, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    fakeDocs([receipt({ state: "queued", lines: [] }), receipt({ id: "r2", title: "Bad one", state: "failed", problem: "Homebox didn't answer.", lines: [] })]);
    renderApp("/documents");
    expect(await screen.findByText("The monthly AI limit is reached.")).toBeInTheDocument();
    expect(screen.getByText("Homebox didn't answer.")).toBeInTheDocument();
  });

  it("polls at docPoll.ms while checking is true, and stops when it is false", async () => {
    docPoll.ms = 40;
    const f = fakeDocs([receipt()]);
    f.checking = true;
    let reads = 0;
    server.use(
      http.get("/api/v1/documents", () => {
        reads++;
        return HttpResponse.json({ receipts: [], checking: f.checking, problem: null });
      }),
    );
    renderApp("/documents");
    await waitFor(() => expect(reads).toBeGreaterThanOrEqual(3));
    f.checking = false;
    await waitFor(() => expect(screen.queryByRole("button", { name: "Checking…" })).not.toBeInTheDocument());
    const settled = reads;
    await new Promise((r) => setTimeout(r, 200));
    expect(reads - settled).toBeLessThanOrEqual(1);
  });
});
