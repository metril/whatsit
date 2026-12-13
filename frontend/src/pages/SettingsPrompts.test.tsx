import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../test/server.ts";
import { createQueryClient } from "../api/query.ts";
import { DraftEditor } from "../components/DraftEditor.tsx";
import { fakeBackend, member } from "../test/backend.ts";
import { draft, fakeDrafts, groupAi } from "../test/drafts.ts";
import { fakePrompts } from "../test/prompts.ts";
import { PromptsSection } from "./settings/PromptsSection.tsx";
import { photo, SID } from "../test/sessions.ts";
import { isOff, renderApp } from "../test/utils.tsx";

const HOME = "c0000000-0000-4000-8000-000000000001";
const region = async (name: string) => within(await screen.findByRole("region", { name }));
async function open(title: string, setup?: (p: ReturnType<typeof fakePrompts>) => void) {
  fakeBackend();
  const p = fakePrompts();
  setup?.(p);
  renderApp("/settings");
  const user = userEvent.setup();
  const prompts = await region("Prompts");
  await user.click(await prompts.findByRole("button", { name: `Edit ${title}` }));
  return { p, user, prompts };
}

describe("Settings: prompts", () => {
  it("lists the 8 prompts with Edited or Default and a dot when the default improved", async () => {
    fakeBackend();
    const p = fakePrompts();
    p.of("tidy").edited = true;
    p.of("tidy").default_improved = true;
    renderApp("/settings");
    const prompts = await region("Prompts");
    const rows = await prompts.findAllByRole("listitem");
    expect(rows).toHaveLength(8);
    expect(within(rows[0]).getByText("Read a photo")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Default")).toBeInTheDocument();
    expect(within(rows[6]).getByText("Edited")).toBeInTheDocument();
    expect(within(rows[6]).getByRole("img", { name: "A newer default is available" })).toBeInTheDocument();
    expect(within(rows[0]).queryByRole("img")).not.toBeInTheDocument();
  });

  it("a person who is not an admin sees a plain line", async () => {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <PromptsSection admin={false} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Only admins can change prompts.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Edit/ })).not.toBeInTheDocument();
  });

  it("the editor shows the fixed part read-only, a counter, and Save is off when blank or too long", async () => {
    const { user, prompts } = await open("Read a photo", (p) => (p.of("recognise").text = "x".repeat(1234)));
    expect(await prompts.findByRole("heading", { name: "Read a photo" })).toHaveFocus();
    expect(prompts.getByText("Always sent after your text (can't be edited)")).toBeInTheDocument();
    expect(prompts.getByText("Fixed rules for recognise.")).toBeInTheDocument();
    expect(prompts.getByText(/always applies/i)).toBeInTheDocument();
    expect(prompts.getByText("1234 / 4000")).toBeInTheDocument();
    const box = prompts.getByLabelText("Prompt");
    expect(isOff(prompts.getByRole("button", { name: "Save" }))).toBe(true); // nothing changed
    await user.clear(box);
    expect(isOff(prompts.getByRole("button", { name: "Save" }))).toBe(true);
    expect(prompts.getByText("0 / 4000")).toBeInTheDocument();
    fireEvent.change(box, { target: { value: "y".repeat(4001) } });
    expect(isOff(prompts.getByRole("button", { name: "Save" }))).toBe(true);
    expect(prompts.getByText("4001 / 4000")).toBeInTheDocument();
    fireEvent.change(box, { target: { value: "New words" } });
    expect(isOff(prompts.getByRole("button", { name: "Save" }))).toBe(false);
  });

  it("saving sends the text and the version seen, and announces it", async () => {
    const { p, user, prompts } = await open("Read a photo");
    const box = await prompts.findByLabelText("Prompt");
    await user.clear(box);
    await user.type(box, "New words");
    await user.click(prompts.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(p.calls.at(-1)).toEqual({ method: "PUT", path: "save recognise", body: { text: "New words", version: 1 } }));
    await waitFor(() => expect(screen.getByRole("status", { name: "Prompt messages" })).toHaveTextContent("Saved."));
  });

  it("Reset asks first, then goes back to the default", async () => {
    const { p, user, prompts } = await open("Tidy an item", (p) => {
      Object.assign(p.of("tidy"), { edited: true, text: "Mine" });
    });
    await user.click(await prompts.findByRole("button", { name: "Reset to default" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("Go back to the app's default? Your version stays in History.")).toBeInTheDocument();
    expect(p.calls).toHaveLength(0);
    await user.click(dialog.getByRole("button", { name: "Reset to default" }));
    await waitFor(() => expect(p.calls.at(-1)).toEqual({ method: "POST", path: "reset tidy", body: { version: 1 } }));
    await waitFor(() => expect(prompts.getByLabelText("Prompt")).toHaveValue("Default tidy words."));
  });

  it("History lists who, when and the note, and Use this version restores", async () => {
    const { p, user, prompts } = await open("Tidy an item", (p) => {
      Object.assign(p.of("tidy"), { edited: true, text: "Newer", version: 3 });
      p.history.tidy = [
        { id: 31, text: "Newer", note: "edited", saved_by: "Ada Admin", saved_at: "2026-12-13T09:30:00Z" },
        { id: 21, text: "Older", note: "reset", saved_by: null, saved_at: "2026-12-12T09:30:00Z" },
      ];
    });
    const history = within(await prompts.findByRole("region", { name: "History" }));
    const rows = await history.findAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Ada Admin");
    expect(rows[0]).toHaveTextContent("Edited");
    expect(rows[1]).toHaveTextContent("Reset");
    await user.click(within(rows[1]).getByRole("button", { name: "Use this version" }));
    await waitFor(() => expect(p.calls.at(-1)).toEqual({ method: "POST", path: "restore tidy 21", body: { version: 3 } }));
    await waitFor(() => expect(prompts.getByLabelText("Prompt")).toHaveValue("Older"));
  });

  it("the update notice offers Compare, Use new default and Keep mine", async () => {
    const setup = (p: ReturnType<typeof fakePrompts>) => Object.assign(p.of("chat"), { edited: true, default_improved: true, text: "Mine", default_text: "Better default" });
    const one = await open("Ask about items", setup);
    await one.user.click(await one.prompts.findByRole("button", { name: "Compare" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Compare" }));
    expect(dialog.getByText("Mine")).toBeInTheDocument();
    expect(dialog.getByText("Better default")).toBeInTheDocument();
    await one.user.keyboard("{Escape}");
    expect(one.p.calls).toHaveLength(0);
    await one.user.click(one.prompts.getByRole("button", { name: "Keep mine" }));
    await waitFor(() => expect(one.p.calls.at(-1)).toEqual({ method: "POST", path: "keep chat", body: { version: 1 } }));
    await waitFor(() => expect(one.prompts.queryByRole("button", { name: "Keep mine" })).not.toBeInTheDocument());
  });

  it("Use new default calls reset", async () => {
    const { p, user, prompts } = await open("Ask about items", (p) => Object.assign(p.of("chat"), { edited: true, default_improved: true, text: "Mine" }));
    await user.click(await prompts.findByRole("button", { name: "Use new default" }));
    await waitFor(() => expect(p.calls.at(-1)).toEqual({ method: "POST", path: "reset chat", body: { version: 1 } }));
  });

  it("a conflict says someone else changed it and Reload brings their version", async () => {
    const { p, user, prompts } = await open("Read a photo");
    const box = await prompts.findByLabelText("Prompt");
    p.conflict = true;
    await user.type(box, " more");
    await user.click(prompts.getByRole("button", { name: "Save" }));
    expect(await prompts.findByText(/Someone changed this prompt/)).toBeInTheDocument();
    Object.assign(p.of("recognise"), { text: "Their words", edited: true, version: 2 });
    await waitFor(() => expect(prompts.getByRole("heading", { name: "Changed elsewhere" })).toHaveFocus());
    await user.click(prompts.getByRole("button", { name: "Reload" }));
    const ask = within(await screen.findByRole("dialog"));
    expect(ask.getByText(/unsaved text/i)).toBeInTheDocument();
    await user.click(ask.getByRole("button", { name: "Replace my text" }));
    await waitFor(() => expect(prompts.getByLabelText("Prompt")).toHaveValue("Their words"));
    expect(prompts.queryByText(/Someone changed this prompt/)).not.toBeInTheDocument();
  });
});

describe("Settings: try it", () => {
  it("sends the unsaved text, shows both sides with changed rows marked", async () => {
    const { p, user, prompts } = await open("Read a photo");
    const box = await prompts.findByLabelText("Prompt");
    await user.clear(box);
    await user.type(box, "Draft words");
    expect(prompts.getByText("Runs the AI twice and counts toward the monthly limit. Nothing is saved.")).toBeInTheDocument();
    await user.upload(prompts.getByLabelText("Photo"), new File(["abc"], "p.jpg", { type: "image/jpeg" }));
    expect(prompts.getByLabelText("Collection")).toHaveValue(HOME);
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    await waitFor(() => expect(p.calls.at(-1)?.path).toBe("try recognise"));
    expect(p.calls.at(-1)?.body).toEqual({ text: "Draft words", photo: "YWJj", collection_id: HOME });
    const current = within(await prompts.findByRole("group", { name: "Current prompt" }));
    const drafted = within(await prompts.findByRole("group", { name: "Draft" }));
    expect(current.getByText("Old")).toBeInTheDocument();
    expect(drafted.getByText("New")).toBeInTheDocument();
    expect(drafted.getByText("Changed")).toBeInTheDocument();
    expect(current.queryByText("Changed")).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Prompt messages" })).toHaveTextContent("Try finished.");
  });

  it("shows the paused copy and its reason on 409", async () => {
    const { p, user, prompts } = await open("Ask about items", (p) => (p.tryStatus = 409));
    await user.type(await prompts.findByLabelText("Question"), "where?");
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    expect(await prompts.findByText("AI is paused. Trying needs it on.")).toBeInTheDocument();
    expect(prompts.getByText("AI is paused until the monthly limit resets.")).toBeInTheDocument();
    expect(p.calls.at(-1)?.body).toEqual({ text: "Default chat words.", question: "where?", collection_id: HOME });
  });

  it("marks a row the draft dropped", async () => {
    const { user, prompts } = await open("Ask about items", (p) => {
      p.tryOut = { current: { rows: [{ label: "Notes", value: "Old" }, { label: "Answer", value: "A" }], error: null }, draft: { rows: [{ label: "Answer", value: "A" }], error: null } };
    });
    await user.type(await prompts.findByLabelText("Question"), "where?");
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    const drafted = within(await prompts.findByRole("group", { name: "Draft" }));
    expect(drafted.getByText("Notes")).toBeInTheDocument();
    expect(drafted.getByText("Removed")).toBeInTheDocument();
  });
});

describe("Settings: try it picks real things", () => {
  it("try it item picker has a legend", async () => {
    const { prompts } = await open("Tidy an item");
    expect(await prompts.findByRole("group", { name: "Item" })).toBeInTheDocument();
    expect(prompts.getByRole("heading", { name: "Try your draft" })).toBeInTheDocument();
  });

  it("an item is searched and chosen, not typed", async () => {
    const { p, user, prompts } = await open("Tidy an item");
    await user.click(await prompts.findByRole("button", { name: "Choose an item" }));
    await user.type(await prompts.findByLabelText("Search Homebox"), "hammer");
    await user.click(await prompts.findByRole("button", { name: /Claw hammer/ }));
    await waitFor(() => expect(p.calls.some((c) => c.path === `items ${HOME} hammer`)).toBe(true));
    expect(await prompts.findByText("Claw hammer, Shed")).toBeInTheDocument();
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    await waitFor(() => expect(p.calls.at(-1)?.body).toEqual({ text: "Default tidy words.", collection_id: HOME, item_id: "i1" }));
  });

  it("a document is picked from the list, or typed as a number", async () => {
    const { p, user, prompts } = await open("Match a document", () => server.use(http.get("/api/v1/documents", () => HttpResponse.json({ receipts: [{ id: "r1", doc_id: 42, title: "Invoice" }], checking: false, problem: null }))));
    await prompts.findByRole("option", { name: "Invoice" });
    await user.selectOptions(prompts.getByLabelText("Document"), "42");
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    await waitFor(() => expect(p.calls.at(-1)?.body).toEqual({ text: "Default match words.", collection_id: HOME, document_id: "42" }));
    await user.selectOptions(prompts.getByLabelText("Document"), "");
    await user.type(prompts.getByLabelText("Or a document number"), "7");
    await user.click(prompts.getByRole("button", { name: "Try it" }));
    await waitFor(() => expect(p.calls.at(-1)?.body).toEqual({ text: "Default match words.", collection_id: HOME, document_id: "7" }));
  });
});

describe("Settings: unsaved text", () => {
  it("Use new default and Use this version ask before replacing typed text", async () => {
    const { p, user, prompts } = await open("Ask about items", (p) => Object.assign(p.of("chat"), { edited: true, default_improved: true, text: "Mine" }));
    await user.type(await prompts.findByLabelText("Prompt"), " plus");
    await user.click(prompts.getByRole("button", { name: "Use new default" }));
    const ask = within(await screen.findByRole("dialog"));
    await user.click(ask.getByRole("button", { name: "Cancel" }));
    expect(p.calls).toHaveLength(0);
    await user.click(prompts.getByRole("button", { name: "Reset to default" }));
    expect(within(await screen.findByRole("dialog")).getByText(/unsaved text/i)).toBeInTheDocument();
  });
});

describe("Settings: field rules", () => {
  it("one row per built-in field, and custom fields are added and removed up to 10", async () => {
    const b = fakeBackend();
    fakePrompts();
    b.settings.field_rules = { fields: { size: "Always in mm" }, custom: [{ name: "Colour", rule: "The main colour" }] };
    renderApp("/settings");
    const rules = await region("Field rules");
    for (const label of ["Name", "Description", "Maker", "Model", "Serial number", "Size", "How many", "Notes", "Tags"]) expect(await rules.findByLabelText(label)).toBeInTheDocument();
    expect(rules.getByLabelText("Size")).toHaveValue("Always in mm");
    expect(rules.getByText("1 of 10 custom fields")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(rules.getByRole("button", { name: "Add a custom field" }));
    await user.type(rules.getByLabelText("Custom field 2 name"), "Voltage");
    await user.type(rules.getByLabelText("Custom field 2 rule"), "In volts");
    await user.click(rules.getByRole("button", { name: "Remove Colour" }));
    await user.click(rules.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ field_rules: { fields: { size: "Always in mm" }, custom: [{ name: "Voltage", rule: "In volts" }] } }]),
    );
  });

  it("stops adding at 10", async () => {
    const b = fakeBackend();
    fakePrompts();
    b.settings.field_rules = { fields: {}, custom: Array.from({ length: 10 }, (_, i) => ({ name: `F${i}`, rule: "r" })) };
    renderApp("/settings");
    const rules = await region("Field rules");
    expect(await rules.findByText("10 of 10 custom fields")).toBeInTheDocument();
    expect(isOff(rules.getByRole("button", { name: "Add a custom field" }))).toBe(true);
  });
});

describe("review: custom fields", () => {
  it("shows a row per configured custom field and sends custom in the patch", async () => {
    const b = fakeBackend();
    b.settings.field_rules = { fields: {}, custom: [{ name: "Colour", rule: "x" }, { name: "Voltage", rule: "y" }] };
    const s = fakeDrafts();
    s.groups = { g1: groupAi("done") };
    s.drafts = [draft("g1", "Lamp", { photo_id: photo(1).id, custom: { Colour: "Red" } })];
    render(
      <QueryClientProvider client={createQueryClient()}>
        <DraftEditor draft={s.drafts[0]} photos={[photo(1)]} sessionId={SID} recent={[]} />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    const colour = await screen.findByLabelText("Colour");
    expect(colour).toHaveValue("Red");
    expect(await screen.findByLabelText("Voltage")).toHaveValue("");
    expect(screen.getAllByText("Added only if the item has no field of this name.").length).toBeGreaterThan(0);
    await user.type(screen.getByLabelText("Voltage"), "12 V");
    await user.tab();
    await waitFor(() => expect(s.calls.some((c) => c.path.startsWith("patch"))).toBe(true));
    expect(s.calls.find((c) => c.path.startsWith("patch"))?.body).toEqual({ revision: 1, custom: { Colour: "Red", Voltage: "12 V" } });
  });
});

describe("review: custom fields for everyone", () => {
  it("draft editor notes dropped custom field from the server", async () => {
    const b = fakeBackend({ me: { state: "signed_in", user: member } });
    b.settings.field_rules = { fields: {}, custom: [{ name: "Colour", rule: "x" }] };
    const s = fakeDrafts();
    s.configured = ["Colour"];
    s.groups = { g1: groupAi("done") };
    s.drafts = [draft("g1", "Lamp", { photo_id: photo(1).id, custom: { colour: "Red" } })]; // the server spells it as configured
    render(
      <QueryClientProvider client={createQueryClient()}>
        <DraftEditor draft={s.drafts[0]} photos={[photo(1)]} sessionId={SID} recent={[]} />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Colour"), "x");
    await user.tab();
    await waitFor(() => expect(s.calls.some((c) => c.path.startsWith("patch"))).toBe(true));
    expect(screen.queryByText(/removed in Settings was left out/)).not.toBeInTheDocument(); // a respelling is not a removal
  });

  it("a member sees the configured rows, and a removed name is noted", async () => {
    const b = fakeBackend({ me: { state: "signed_in", user: member } });
    b.settings.field_rules = { fields: {}, custom: [{ name: "Colour", rule: "x" }] };
    const s = fakeDrafts();
    s.configured = ["Colour"];
    s.groups = { g1: groupAi("done") };
    s.drafts = [draft("g1", "Lamp", { photo_id: photo(1).id, custom: { Old: "keep" } })];
    render(
      <QueryClientProvider client={createQueryClient()}>
        <DraftEditor draft={s.drafts[0]} photos={[photo(1)]} sessionId={SID} recent={[]} />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Colour"), "Red");
    await user.tab();
    expect(await screen.findByText(/removed in Settings was left out/)).toBeInTheDocument();
    expect(b.calls.some((c) => c.path === "/settings")).toBe(false);
  });
});
