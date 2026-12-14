import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { labelPoll } from "../api/query.ts";
import { fakeBackend } from "../test/backend.ts";
import { fakeLabels, label, print } from "../test/labels.ts";
import { SID } from "../test/sessions.ts";
import { isOff, renderApp, settle } from "../test/utils.tsx";

beforeEach(() => {
  labelPoll.ms = 3_600_000; // only the tests that want polling turn it on
  fakeBackend();
});
afterEach(() => {
  labelPoll.ms = 2000;
});
const open = () => renderApp(`/sessions/${SID}/labels`);

describe("the labels page", () => {
  it("opening labels asks for designs once", async () => {
    const f = fakeLabels([label(1), label(2)]);
    open();
    await screen.findByText("Item 1");
    await settle();
    expect(f.calls.filter((c) => c.path === "make")).toHaveLength(1);
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
  });

  it("adjust sends words and shows designing", async () => {
    const f = fakeLabels([label(1)]);
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Adjust" }));
    const box = screen.getByRole("textbox", { name: "Tell AI how to change it" });
    expect(box).toHaveAttribute("maxlength", "300");
    await user.type(box, "Drop the ID");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(f.calls.find((c) => c.path === "adjust l1")?.body).toEqual({ revision: 1, words: "Drop the ID" }));
    expect(await screen.findByText("Designing…")).toBeInTheDocument();
  });

  it("print sends one request id across retries", async () => {
    const f = fakeLabels([label(1), label(2)]);
    f.printFails = 1;
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Print 2 labels" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the label maker");
    await user.click(screen.getByRole("button", { name: "Print 2 labels" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "print")).toHaveLength(2));
    const [a, b] = f.calls.filter((c) => c.path === "print").map((c) => (c.body as { request_id: string }).request_id);
    expect(a).toBe(b);
    expect(a.length).toBeGreaterThanOrEqual(8);
  });

  it("print disabled while designing or stale", async () => {
    const f = fakeLabels([label(1), label(2, { state: "designing" })]);
    open();
    const user = userEvent.setup();
    const press = await screen.findByRole("button", { name: /^Print/ });
    expect(isOff(press)).toBe(true);
    await user.click(press);
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
  });

  it("stale labels offer to fit the new tape", async () => {
    const f = fakeLabels([label(1, { stale: true })], { tape: { width_mm: 24, family: "tze" } });
    open();
    const user = userEvent.setup();
    expect(isOff(await screen.findByRole("button", { name: /^Print/ }))).toBe(true);
    await screen.findByText("Item 1");
    await user.click(screen.getByRole("button", { name: "Fit to the new tape" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "make")).toHaveLength(2));
  });

  it("print is disabled while a print is live", async () => {
    fakeLabels([label(1)], { prints: [print({ state: "printing", label_ids: ["l1"] })] });
    open();
    expect(isOff(await screen.findByRole("button", { name: /^Print/ }))).toBe(true);
  });

  it("says why designing waits when the AI is paused, and only then", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    fakeLabels([label(1, { state: "designing" })]);
    open();
    expect(await screen.findByText("The monthly AI limit is reached.")).toBeInTheDocument();
  });

  it("says nothing of a pause when no label is designing", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly AI limit is reached." } };
    fakeLabels([label(1)]);
    open();
    await screen.findByText("Item 1");
    expect(screen.queryByText("The monthly AI limit is reached.")).not.toBeInTheDocument();
  });

  it("reprint asks first", async () => {
    const f = fakeLabels([label(1, { printed: { by: "Ada", at: "2026-12-12T10:00:00Z" } }), label(2)]);
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("Printed by Ada")).toBeInTheDocument();
    const press = screen.getByRole("button", { name: "Print 2 labels" });
    await user.click(press);
    const dialog = await screen.findByRole("dialog", { name: "Print these again?" });
    expect(dialog).toHaveTextContent("1 of these was printed already");
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Print 2 labels" })).toHaveFocus();
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Print 2 labels" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Print again" }));
    await waitFor(() => expect(f.calls.filter((c) => c.path === "print")).toHaveLength(1));
  });

  it("no label maker says ask an admin", async () => {
    const f = fakeLabels([]);
    f.makeError = { status: 503, code: "labelmaker_off", message: "Ask an admin to connect the label maker." };
    open();
    expect(await screen.findByText("Ask an admin to connect the label maker.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Print/ })).not.toBeInTheDocument();
  });

  it("hostile label text is plain text", async () => {
    const evil = `<img src=x onerror=alert(1)><b>Hi</b>`;
    fakeLabels([label(1, { name: evil, lines: [evil, "<script>x</script>"], problem: null })]);
    const { container } = open();
    expect(await screen.findByText(evil)).toBeInTheDocument();
    expect(container.querySelector("b, script, img[src='x']")).toBeNull();
    expect(screen.getByRole("img")).toHaveAttribute("alt", `${evil}, <script>x</script>`);
  });

  it("polls while something is designing, and says when it is ready", async () => {
    labelPoll.ms = 20;
    const f = fakeLabels([label(1, { state: "designing" })]);
    open();
    await screen.findByText("Designing…");
    f.out.labels[0].state = "ready";
    await waitFor(() => expect(screen.queryByText("Designing…")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByText("Labels are ready.")).toBeInTheDocument());
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
  });

  it("polling survives one failed poll", async () => {
    labelPoll.ms = 20;
    const f = fakeLabels([label(1, { state: "designing" })]);
    open();
    await screen.findByText("Designing…");
    f.readFails = 1;
    f.out.labels[0].state = "ready";
    await waitFor(() => expect(screen.queryByText("Designing…")).not.toBeInTheDocument(), { timeout: 3000 });
    expect(f.readFails).toBe(0);
  });

  it("a failed label on the old tape does not block printing", async () => {
    fakeLabels([label(1), label(2, { state: "failed", stale: true })]);
    open();
    const press = await screen.findByRole("button", { name: "Print 1 label" });
    expect(isOff(press)).toBe(false);
    expect(screen.queryByRole("button", { name: "Fit to the new tape" })).not.toBeInTheDocument();
  });

  it("a print that may have printed asks first, and says how many", async () => {
    const f = fakeLabels([label(1), label(2)], { prints: [print({ state: "failed", label_ids: ["l1", "l2"], printed_ids: [], problem: "The label maker may have printed some of these. Check before printing again." })] });
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Print 2 labels" }));
    const dialog = await screen.findByRole("dialog", { name: "Print these again?" });
    expect(dialog).toHaveTextContent("Check the label maker first");
    expect(dialog).toHaveTextContent("2 of these");
    expect(f.calls.filter((c) => c.path === "print")).toHaveLength(0);
  });

  it("a failed label can be tried again", async () => {
    const f = fakeLabels([label(1, { state: "failed", problem: "The label maker did not like it.", picked: false })]);
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("The label maker did not like it.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(f.calls.find((c) => c.path === "retry l1")?.body).toEqual({ revision: 1 }));
  });

  it("a waiting label says to tick it", async () => {
    const f = fakeLabels([label(1, { state: "waiting", picked: false, kind: null, lines: [] })]);
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("Tick to make a label")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /Item 1/ }));
    await waitFor(() => expect(f.calls.find((c) => c.path === "pick l1")?.body).toEqual({ revision: 1, on: true }));
  });
});
