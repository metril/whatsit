import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { docPoll } from "../api/query.ts";
import { fakeBackend } from "../test/backend.ts";
import { fakeDocs, line, receipt, RID } from "../test/documents.ts";
import { renderApp } from "../test/utils.tsx";

beforeEach(() => {
  docPoll.ms = 3_600_000;
  const b = fakeBackend();
  b.connections.paperless = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
});
afterEach(() => {
  docPoll.ms = 5000;
});
const open = () => renderApp(`/documents/${RID}`);
const date = { field: "purchase_date" as const, value: "2026-11-02", current: null, replace: false };

describe("a receipt", () => {
  it("changing a line item sends revision", async () => {
    const f = fakeDocs([receipt({ lines: [line(1, { item: null })] })]);
    f.items = [{ id: "00000000-0000-4000-8000-0000000000aa", name: "Claw hammer", place: "Garage", url: null }];
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("No item")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Choose an item" }));
    await user.type(screen.getByRole("searchbox", { name: "Search Homebox" }), "claw");
    await user.click(await screen.findByRole("button", { name: /Claw hammer/ }));
    expect(await screen.findByText("Claw hammer")).toBeInTheDocument();
    expect(f.calls.find((c) => c.path === "line l1")?.body).toEqual({ revision: 3, item_id: "00000000-0000-4000-8000-0000000000aa", replace: [] });
    expect(screen.queryByText("Add 1 to its quantity")).not.toBeInTheDocument();
  });

  it("replace boxes start unticked", async () => {
    const f = fakeDocs([receipt({ lines: [line(1, { proposals: [date, { field: "purchase_from", value: "Tool Shop", current: "Old shop", replace: false }] })] })]);
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("Purchase date: 2 November 2026")).toBeInTheDocument();
    expect(screen.getByText("Purchase from: Tool Shop")).toBeInTheDocument();
    expect(screen.getByText(/Now: Old shop/)).toBeInTheDocument();
    const box = screen.getByRole("checkbox", { name: /Replace/ });
    expect(box).not.toBeChecked();
    expect(screen.getAllByRole("checkbox")).toHaveLength(1); // an empty field has nothing to replace
    await user.click(box);
    await waitFor(() => expect(f.calls.find((c) => c.path === "line l1")?.body).toEqual({ revision: 3, item_id: "i1", replace: ["purchase_from"] }));
    expect(await screen.findByRole("checkbox", { name: /Replace/ })).toBeChecked();
  });

  it("approve sends one request id across retries", async () => {
    const f = fakeDocs([receipt()]);
    f.approveFails = [{ status: 500, code: "server_error", message: "Try again later." }];
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve receipt" }));
    expect(await screen.findByText("Try again later.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Approve receipt" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "approve")).toHaveLength(2));
    const ids = f.calls.filter((c) => c.path === "approve").map((c) => (c.body as { request_id: string }).request_id);
    expect(ids[0]).toBe(ids[1]);
    expect(f.calls.filter((c) => c.path === "approve").every((c) => (c.body as { revision: number }).revision === 3)).toBe(true);
    expect(await screen.findByText("Saved to Homebox.")).toBeInTheDocument();
  });

  it("shared item is flagged", async () => {
    fakeDocs([receipt({ lines: [line(1), line(2, { item: { id: "i1", name: "Item 1" }, shared: true })] })]);
    open();
    expect(await screen.findByText("This item is also on an earlier line. It is filled once.")).toBeInTheDocument();
  });

  it("failed line offers try again", async () => {
    const f = fakeDocs([receipt({ state: "failed", lines: [line(1, { state: "failed", problem: "Homebox didn't answer." }), line(2, { state: "saved" })] })]);
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("Homebox didn't answer.")).toBeInTheDocument();
    expect(screen.getByText("Saved")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(f.calls.some((c) => c.path === "retry")).toBe(true));
  });

  it("hostile document text is plain text", async () => {
    const evil = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
    fakeDocs([receipt({ title: evil, sender: evil, lines: [line(1, { text: evil, reason: evil, item: { id: "i1", name: evil }, proposals: [{ ...date, value: evil }] })], link: "javascript:alert(1)" })]);
    const { container } = open();
    expect((await screen.findAllByText(evil, { exact: false })).length).toBeGreaterThan(3);
    expect(container.querySelector("main img[src='x']")).toBeNull();
    expect(container.querySelector("main b")).toBeNull();
    expect(screen.queryByRole("link", { name: "Open in Paperless" })).not.toBeInTheDocument();
  });

  it("Not for any item asks first and then leaves", async () => {
    const f = fakeDocs([receipt()]);
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Not for any item" }));
    const dialog = await screen.findByRole("dialog");
    expect(f.calls.some((c) => c.path === "dismiss")).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Not for any item" }));
    await waitFor(() => expect(f.calls.find((c) => c.path === "dismiss")?.body).toEqual({ revision: 3 }));
    expect(await screen.findByRole("heading", { name: "Documents" })).toBeInTheDocument();
  });

  it("a queued receipt says why when AI is paused", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, on: false, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    fakeDocs([receipt({ state: "queued", lines: [] })]);
    open();
    expect(await screen.findByText("The monthly AI limit is reached.")).toBeInTheDocument();
  });

  it("a stale change shows the refusal and reads the receipt again", async () => {
    const f = fakeDocs([receipt({ lines: [line(1, { proposals: [{ ...date, current: "2026-01-01" }] })] })]);
    f.lineFails = { status: 409, code: "stale", message: "This receipt changed. Reload and try again." };
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("checkbox", { name: /Replace/ }));
    expect(await screen.findByText("This receipt changed. Reload and try again.")).toBeInTheDocument();
    f.lineFails = null;
    expect(screen.getByRole("checkbox", { name: /Replace/ })).not.toBeChecked();
  });

  it("focus returns to the item button when the picker closes", async () => {
    fakeDocs([receipt()]);
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Change item" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Change item" })).toHaveFocus());
  });

  it("the dismiss dialog names the lines already linked", async () => {
    fakeDocs([receipt({ state: "failed", lines: [line(1, { state: "saved" }), line(2, { state: "saved" }), line(3, { state: "failed" })] })]);
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Not for any item" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("2 lines are already linked in Homebox and stay linked. Nothing more is written.")).toBeInTheDocument();
  });

  it("the dismiss dialog says one line in the singular", async () => {
    fakeDocs([receipt({ state: "failed", lines: [line(1, { state: "saved" })] })]);
    open();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Not for any item" }));
    expect(await screen.findByText("1 line is already linked in Homebox and stays linked. Nothing more is written.")).toBeInTheDocument();
  });

  it("the dismiss dialog keeps its text when no line is linked", async () => {
    fakeDocs([receipt({ state: "failed", lines: [line(1, { state: "failed" })] })]);
    open();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Not for any item" }));
    expect(await screen.findByText("This document leaves your list. Nothing is written to Homebox.")).toBeInTheDocument();
  });

  it("shows Now as it will be written: Lifetime, and a formatted price", async () => {
    fakeDocs([
      receipt({
        lines: [
          line(1, {
            proposals: [
              { field: "warranty_expires", value: "2028-01-01", current: "lifetime", replace: false },
              { field: "purchase_price", value: "89.5", current: "12.5", replace: false },
            ],
          }),
        ],
      }),
    ]);
    open();
    expect(await screen.findByText("Now: Lifetime ·")).toBeInTheDocument();
    expect(screen.getByText("Purchase price: $89.50")).toBeInTheDocument();
    expect(screen.getByText("Now: $12.50 ·")).toBeInTheDocument();
  });

  it("a stale refusal reads the receipt again and shows the new text", async () => {
    const f = fakeDocs([receipt({ lines: [line(1, { proposals: [{ ...date, current: "2026-01-01" }] })] })]);
    f.lineFails = { status: 409, code: "stale", message: "This receipt changed. Reload and try again." };
    open();
    const user = userEvent.setup();
    const box = await screen.findByRole("checkbox", { name: /Replace/ });
    const before = f.calls.filter((c) => c.path === "get").length;
    f.receipts[0]!.lines[0]!.text = "Changed elsewhere";
    await user.click(box);
    expect(await screen.findByText("Changed elsewhere")).toBeInTheDocument();
    expect(f.calls.filter((c) => c.path === "get").length).toBeGreaterThan(before);
  });

  it("dates are written out, and only a warranty can be Lifetime", async () => {
    fakeDocs([
      receipt({
        lines: [
          line(1, {
            proposals: [
              { field: "warranty_expires", value: "2028-01-05", current: "2027-03-01", replace: false },
              { field: "warranty_details", value: "Parts only", current: "lifetime", replace: false },
            ],
          }),
        ],
      }),
    ]);
    open();
    expect(await screen.findByText("Warranty expires: 5 January 2028")).toBeInTheDocument();
    expect(screen.getByText("Now: 1 March 2027 ·")).toBeInTheDocument();
    expect(screen.getByText("Now: lifetime ·")).toBeInTheDocument();
  });
});
