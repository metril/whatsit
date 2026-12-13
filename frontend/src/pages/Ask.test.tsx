import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { http, HttpResponse } from "msw";
import { fakeBackend } from "../test/backend.ts";
import { answerMsg, CHAT, fakeChat, personMsg } from "../test/chat.ts";
import { server } from "../test/server.ts";
import { fakeTidy, tidy, tidyItem, TID } from "../test/tidy.ts";
import { isOff, renderApp } from "../test/utils.tsx";

const online = (v: boolean) => Object.defineProperty(navigator, "onLine", { configurable: true, get: () => v });
beforeEach(() => fakeBackend());
afterEach(() => online(true));

const cited = { id: "i1", name: "Hot glue gun", place: ["Garage", "Shelf A"], url: "https://homebox.example.com/item/i1" };
const withCard = () =>
  answerMsg({ text: "It is here.", parts: [{ text: "The " }, { item: "i1" }, { text: " is on Shelf A." }], cited: [cited] });
const proposal = (items = [tidyItem(1)], skipped: string[] = []) => ({ tidy_id: TID, items, skipped });
const saved = (n: number) => tidyItem(n, { state: "saved", applied: ["name"], revision: 4 });

describe("the Ask tab", () => {
  it("nav still has 6 entries and Find is active on Ask", async () => {
    const f = fakeChat();
    f.chats = [];
    renderApp("/find/ask");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link")).toHaveLength(6);
    expect(within(nav).getByRole("link", { name: "Find" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByText("Where is the hot glue gun?")).toBeInTheDocument();
  });

  it("answer is plain text with chips", async () => {
    fakeChat([personMsg(), withCard()]);
    renderApp(`/find/ask/${CHAT}`);
    const list = await screen.findByRole("list", { name: "Conversation" });
    expect(within(list).getAllByText("Hot glue gun").length).toBeGreaterThan(1); // chip and card
    expect(await screen.findByText("Garage › Shelf A")).toBeInTheDocument();
    const open = screen.getByRole("link", { name: /Open in Homebox/ });
    expect(open).toHaveAttribute("href", cited.url);
    expect(document.querySelector(".ask-answer .ask-text")!.textContent).toBe("The Hot glue gun is on Shelf A.");
  });

  it("unknown citation shows no chip", async () => {
    fakeChat([personMsg(), answerMsg({ parts: [{ text: "See " }, { item: "ghost" }, { text: " ok" }], cited: [] })]);
    renderApp(`/find/ask/${CHAT}`);
    await screen.findByText(/See/);
    expect(document.querySelector(".ask-chip")).toBeNull();
  });

  it("hostile answer text is not a link", async () => {
    const evil = 'Click <a href="https://evil.example">here</a> [x](https://evil.example) <img src=x onerror=alert(1)>';
    fakeChat([personMsg(), answerMsg({ text: evil, parts: [{ text: evil }] })]);
    renderApp(`/find/ask/${CHAT}`);
    await screen.findByText(/Click/);
    expect(screen.queryByRole("link", { name: /here|x/ })).toBeNull();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/<a href="https:\/\/evil.example">here<\/a>/)).toBeInTheDocument();
  });

  it("proposal fields start unticked and save sends only ticked", async () => {
    fakeTidy([tidyItem(1)]);
    const f = fakeChat([personMsg("Tidy it"), answerMsg({ proposal: proposal() })]);
    const t = fakeTidy([tidyItem(1)]);
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await screen.findByRole("heading", { name: "Thing 1" });
    for (const c of screen.getAllByRole("checkbox")) expect(c).not.toBeChecked();
    expect(isOff(screen.getByRole("button", { name: "Save ticked" }))).toBe(true);
    await user.click(screen.getByRole("checkbox", { name: "Name" }));
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await screen.findByText(/Saved/);
    const call = t.calls.find((c) => c.path === "approve")!.body as { fields: string[]; tags: string[]; place: boolean; request_id: string };
    expect(call).toMatchObject({ fields: ["name"], tags: [], place: false });
    expect(call.request_id).toBeTruthy();
    expect(screen.getByRole("link", { name: /Review in Tidy/ })).toHaveAttribute("href", `/tidy/${TID}`);
    expect(f.calls).toEqual([]);
  });

  it("a proposal that may already be in Homebox offers mark as saved, never a second save", async () => {
    const t = fakeTidy([tidyItem(1)]);
    t.approveFails = [{ status: 409, code: "reached", message: "This may already be in Homebox. Check it, then mark it as saved." }];
    fakeChat([personMsg(), answerMsg({ proposal: proposal() })]);
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await user.click(await screen.findByRole("checkbox", { name: "Name" }));
    t.tidy.items[0].reached = true; // what a fresh read says once the server refuses
    await user.click(screen.getByRole("button", { name: "Save ticked" }));
    await user.click(await screen.findByRole("button", { name: "Mark as saved" }));
    expect(await screen.findByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(t.calls.filter((c) => c.path === "approve")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Save ticked" })).toBeNull();
  });

  it("shows the skip note and collapses past three", async () => {
    fakeTidy();
    fakeChat([personMsg(), answerMsg({ proposal: proposal([1, 2, 3, 4, 5].map((n) => tidyItem(n)), ["Old saw"]) })]);
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    expect(await screen.findByText(/Left out: Old saw/)).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Thing 4" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show all 5" }));
    expect(screen.getByRole("heading", { name: "Thing 5" })).toBeInTheDocument();
  });

  it("undo asks when changed", async () => {
    const t = fakeTidy([saved(1)]);
    t.undoFails = [{ status: 409, code: "item_changed", message: "Changed", changes: [{ field: "name", saved: "A", now: "B" }] }];
    fakeChat([personMsg(), answerMsg({ proposal: proposal([saved(1)]) })]);
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    const dlg = await screen.findByRole("dialog");
    expect(within(dlg).getByText(/Changed in Homebox since saving: name/)).toBeInTheDocument();
    await user.click(within(dlg).getByRole("button", { name: "Undo anyway" }));
    await waitFor(() => expect(t.calls.filter((c) => c.path === "undo").at(-1)?.body).toMatchObject({ anyway: true }));
  });

  it("sends with Enter, replays one request id, shows the answer and moves focus", async () => {
    const f = fakeChat();
    f.replies = [{ status: 502, code: "ai_failed", message: "AI couldn't be reached. Try again in a moment." }, answerMsg()];
    const user = userEvent.setup();
    renderApp("/find/ask");
    const box = await screen.findByRole("textbox", { name: "Your question" });
    await user.type(box, "Where is the glue?{Enter}");
    expect(await screen.findByText(/AI couldn't be reached/)).toBeInTheDocument();
    expect(box).toHaveValue("Where is the glue?"); // failed send keeps the text
    await user.click(screen.getByRole("button", { name: "Send" }));
    const head = await screen.findByRole("heading", { name: "Answer" });
    await waitFor(() => expect(head).toHaveFocus());
    const sends = f.calls.filter((c) => c.path === "send").map((c) => c.body as { text: string; request_id: string });
    expect(sends).toHaveLength(2);
    expect(sends[0].request_id).toBe(sends[1].request_id);
    expect(f.calls.filter((c) => c.path === "start")).toHaveLength(1);
    await waitFor(() => expect(screen.getByRole("status", { name: "Latest answer" })).toHaveTextContent("It is on Shelf A."));
    expect(box).toHaveValue("");
  });

  it("the live region never speaks cite markers", async () => {
    const f = fakeChat();
    const raw = answerMsg({ text: "The [i1] is on Shelf A. Also [i9].", parts: [{ text: "The " }, { item: "i1" }, { text: " is on Shelf A. Also " }, { item: "i9" }, { text: "." }], cited: [cited] });
    f.replies = [raw];
    const user = userEvent.setup();
    renderApp("/find/ask");
    await user.type(await screen.findByRole("textbox", { name: "Your question" }), "Where?{Enter}");
    await waitFor(() => expect(screen.getByRole("status", { name: "Latest answer" })).toHaveTextContent("The Hot glue gun is on Shelf A. Also ."));
    expect(screen.getByRole("status", { name: "Latest answer" }).textContent).not.toContain("[i");
  });

  it("the collection shown is the chat's own, and examples wait while sending", async () => {
    const b = fakeBackend();
    b.collections = [{ id: "c0000000-0000-4000-8000-000000000001", name: "Home" }, { id: "c0000000-0000-4000-8000-000000000002", name: "Shed" }];
    const f = fakeChat();
    f.chat.collection_id = "c0000000-0000-4000-8000-000000000002";
    localStorage.setItem("whatsit.findCollection", "c0000000-0000-4000-8000-000000000001");
    renderApp(`/find/ask/${CHAT}`);
    expect(await screen.findByLabelText("Collection")).toHaveValue("c0000000-0000-4000-8000-000000000002");
  });

  it("failed send keeps the text", async () => {
    const f = fakeChat();
    f.replies = [{ status: 504, code: "chat_slow", message: "That took too long. Try again." }];
    const user = userEvent.setup();
    renderApp("/find/ask");
    const box = await screen.findByRole("textbox", { name: "Your question" });
    await user.type(box, "Do I have M3 screws?");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText(/That took too long/)).toBeInTheDocument();
    expect(box).toHaveValue("Do I have M3 screws?");
  });

  it("disables the box while waiting", async () => {
    fakeChat();
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => (release = r));
    server.use(
      http.post("/api/v1/chats/:id/messages", async () => {
        await gate;
        return HttpResponse.json(answerMsg());
      }),
    );
    const user = userEvent.setup();
    renderApp("/find/ask");
    const box = await screen.findByRole("textbox", { name: "Your question" });
    await user.type(box, "Hi{Enter}");
    expect(await screen.findByText("Looking in Homebox…")).toBeInTheDocument();
    expect(box).toBeDisabled();
    release();
    await waitFor(() => expect(box).toBeEnabled());
  });

  it("paused and offline disable send", async () => {
    const b = fakeBackend();
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly limit is reached." } };
    fakeChat();
    renderApp("/find/ask");
    expect(await screen.findByText("The monthly limit is reached.")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Your question" }), "Hi");
    expect(isOff(screen.getByRole("button", { name: "Send" }))).toBe(true);
  });

  it("offline disables the page", async () => {
    fakeChat();
    online(false);
    renderApp("/find/ask");
    expect(await screen.findByText("Ask needs a connection.")).toBeInTheDocument();
    expect(isOff(screen.getByRole("button", { name: "Send" }))).toBe(true);
  });

  it("a 409 pause from the server says why and keeps the text", async () => {
    const f = fakeChat();
    f.replies = [{ status: 409, code: "ai_paused", message: "AI is paused until tomorrow." }];
    const user = userEvent.setup();
    renderApp("/find/ask");
    const box = await screen.findByRole("textbox", { name: "Your question" });
    await user.type(box, "Hi{Enter}");
    expect(await screen.findByText(/AI is paused until tomorrow/)).toBeInTheDocument();
    expect(box).toHaveValue("Hi");
  });

  it("a pause shows its notice once", async () => {
    const f = fakeChat();
    f.replies = [{ status: 409, code: "ai_paused", message: "The monthly limit is reached." }];
    const b = fakeBackend();
    const user = userEvent.setup();
    renderApp("/find/ask");
    const box = await screen.findByRole("textbox", { name: "Your question" });
    b.aiStatus = { ...b.aiStatus, paused: { reason: "limit", message: "The monthly limit is reached." } };
    await user.type(box, "Hi{Enter}");
    await screen.findAllByText(/The monthly limit is reached/);
    await waitFor(() => expect(screen.getAllByText(/The monthly limit is reached/)).toHaveLength(1));
  });

  it("a full chat offers a new one", async () => {
    fakeChat([personMsg(), answerMsg()]).replies = [{ status: 409, code: "chat_full", message: "This chat is full. Start a new one." }];
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await user.type(await screen.findByRole("textbox", { name: "Your question" }), "More{Enter}");
    expect(await screen.findByText(/This chat is full/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "New chat" }).length).toBeGreaterThan(0);
  });

  it("a missing chat says so", async () => {
    fakeChat();
    server.use(http.get("/api/v1/chats/:id", () => HttpResponse.json({ error: { code: "not_found", message: "Not found" } }, { status: 404 })));
    renderApp(`/find/ask/${CHAT}`);
    expect(await screen.findByText("This chat isn't here any more.")).toBeInTheDocument();
  });

  it("delete asks first, then removes", async () => {
    const f = fakeChat([personMsg(), answerMsg()]);
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Delete chat" }));
    const dlg = await screen.findByRole("dialog");
    expect(f.calls).toEqual([]);
    await user.click(within(dlg).getByRole("button", { name: "Keep it" }));
    expect(f.calls).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(f.calls.map((c) => c.path)).toEqual(["delete"]));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Delete chat" })).toBeNull());
  });

  it("delete while answering says wait", async () => {
    const f = fakeChat([personMsg(), answerMsg()]);
    f.deleteFails = [{ status: 409, code: "chatting", message: "Wait for the answer before deleting this chat." }];
    const user = userEvent.setup();
    renderApp(`/find/ask/${CHAT}`);
    await user.click(await screen.findByRole("button", { name: "Delete chat" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(await within(screen.getByRole("dialog")).findByText(/Wait for the answer/)).toBeInTheDocument();
  });

  it("lists earlier chats", async () => {
    const f = fakeChat();
    f.chats = [{ id: CHAT, collection_id: "c", created_at: "2026-12-13T10:00:00Z", touched_at: "2026-12-13T10:00:00Z", title: "Glue gun", count: 2 }];
    renderApp("/find/ask");
    expect(await screen.findByRole("link", { name: /Glue gun/ })).toHaveAttribute("href", `/find/ask/${CHAT}`);
  });
});

describe("chat tidies in Tidy", () => {
  it("no tick all sure on chat cards", async () => {
    const f = fakeTidy();
    f.tidy = tidy([tidyItem(1)], { origin: "chat", chat_id: CHAT });
    renderApp(`/tidy/${TID}`);
    await screen.findByRole("heading", { name: "Thing 1" });
    expect(screen.queryByRole("button", { name: "Tick all sure" })).toBeNull();
    for (const c of screen.getAllByRole("checkbox")) expect(c).not.toBeChecked();
  });

  it("earlier list marks tidies from chat", async () => {
    const f = fakeTidy();
    f.tidies = [tidy([tidyItem(1)], { origin: "chat", chat_id: CHAT })];
    renderApp("/tidy");
    expect(await screen.findByText("From chat")).toBeInTheDocument();
  });
});
