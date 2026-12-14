import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { createQueryClient, useDrafts } from "../api/query.ts";
import { draft, fakeDrafts, groupAi } from "../test/drafts.ts";
import { photo, SID } from "../test/sessions.ts";
import { DraftEditor } from "./DraftEditor.tsx";

const G = "g1";
const photos = [photo(1), photo(2)];

let lost: string[] = [];
function Editors({ recent = [] as string[], stale = false }) {
  const q = useDrafts(SID);
  const [shown, setShown] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setShown(false)}>close editor</button>
      {shown && q.data?.drafts.map((d) => <DraftEditor key={d.id} draft={d} photos={photos} sessionId={SID} recent={recent} stale={stale} onLost={(m) => lost.push(m)} />)}
    </>
  );
}
function setup(over: Parameters<typeof draft>[2] = {}, recent: string[] = [], stale = false) {
  lost = [];
  const s = fakeDrafts();
  s.groups = { [G]: groupAi("done") };
  s.drafts = [draft(G, "Wood screws", { photo_id: photos[0].id, ...over })];
  s.tags = [{ id: "t1", name: "Hardware" }, { id: "t2", name: "Garden" }];
  const view = render(
    <QueryClientProvider client={createQueryClient()}>
      <Editors recent={recent} stale={stale} />
    </QueryClientProvider>,
  );
  return { s, ...view };
}
const undone = (s: ReturnType<typeof fakeDrafts>) => s.calls.filter((c) => c.path.startsWith("undo"));
const patches = (s: ReturnType<typeof fakeDrafts>) => s.calls.filter((c) => c.path.startsWith("patch"));

describe("the editor", () => {
  it("a saved item whatsit made can be taken back, whoever approved it", async () => {
    const user = userEvent.setup();
    const { s } = setup({ state: "saved", can_undo: true, auto: false, homebox_url: "https://homebox.example.com/item/1" });
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await waitFor(() => expect(undone(s)).toHaveLength(1));
    expect(undone(s)[0].body).toEqual({ revision: 1 });
  });

  it("no undo on a saved item that cannot be taken back", async () => {
    setup({ state: "saved", can_undo: false });
    await screen.findByDisplayValue("Wood screws");
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
  });

  it("size sits beside the photo before approve", async () => {
    setup({ checks: ["size_needed"] });
    const region = await screen.findByRole("group", { name: "Photo and size" });
    expect(within(region).getByRole("group", { name: /Crop/ })).toBeInTheDocument();
    expect(within(region).getByLabelText("Size")).toBeInTheDocument();
    expect(within(region).getByRole("button", { name: "It has no size" })).toBeInTheDocument();
    const approve = screen.getByRole("button", { name: "Approve" });
    expect(region.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(region.contains(approve)).toBe(false);
  });

  it("edits save on blur and only touched fields", async () => {
    const { s } = setup({ manufacturer: "Acme" });
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Name");
    await user.clear(name);
    await user.type(name, "Brass hinge");
    expect(patches(s)).toHaveLength(0); // typing alone sends nothing
    await user.tab();
    await waitFor(() => expect(patches(s)).toHaveLength(1));
    expect(patches(s)[0].body).toEqual({ revision: 1, name: "Brass hinge" });
    await user.click(screen.getByLabelText("Description"));
    await user.tab(); // touched nothing
    expect(patches(s)).toHaveLength(1);
    const qty = screen.getByLabelText("How many");
    await user.clear(qty);
    await user.type(qty, "4");
    await user.tab();
    await waitFor(() => expect(patches(s)).toHaveLength(2));
    expect(patches(s)[1].body).toEqual({ revision: 2, quantity: 4 }); // the new revision, and nothing but what changed
    expect(await screen.findByDisplayValue("Brass hinge")).toBeInTheDocument();
  });

  it("someone else's change reloads the editor", async () => {
    const { s } = setup();
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Name");
    s.conflict = true;
    s.drafts[0].name = "Their name";
    await user.clear(name);
    await user.type(name, "Mine");
    await user.tab();
    expect(await screen.findByText("Someone else changed this. Showing their version.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("Their name"));
  });

  it("size buttons offer no-size, confirm and recent sizes", async () => {
    const { s, unmount } = setup({ checks: ["size_needed"] }, ["M3 x 8", "M4"]);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "M4" }));
    await waitFor(() => expect(patches(s)).toHaveLength(1));
    expect(patches(s)[0].body).toEqual({ revision: 1, size: "M4" });
    await waitFor(() => expect(screen.queryByRole("button", { name: "It has no size" })).not.toBeInTheDocument()); // the size is known now
    unmount();

    const again = setup({ checks: ["size_needed"] });
    await user.click(await screen.findByRole("button", { name: "It has no size" }));
    await waitFor(() => expect(patches(again.s)).toHaveLength(1));
    expect(patches(again.s)[0].body).toEqual({ revision: 1, size_action: "no_size" });
    again.unmount();

    const third = setup({ size: "M3 x 8", checks: ["size_unconfirmed"] });
    expect(await screen.findByRole("button", { name: "Confirm M3 x 8" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "It has no size" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm M3 x 8" }));
    await waitFor(() => expect(patches(third.s)[0].body).toEqual({ revision: 1, size_action: "confirm" }));
  });

  it("only eight recent sizes are offered", async () => {
    setup({ checks: ["size_needed"] }, ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]);
    const region = await screen.findByRole("group", { name: "Photo and size" });
    expect(within(region).getByRole("group", { name: "Sizes used here" }).querySelectorAll("button")).toHaveLength(8);
  });

  it("approve shows why it was refused", async () => {
    const { s } = setup({ checks: ["size_needed"] });
    const user = userEvent.setup();
    s.refuse = { status: 422, code: "needs_size", message: 'Choose a size, or tap "It has no size".' };
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    const region = screen.getByRole("group", { name: "Photo and size" });
    expect(await within(region).findByText('Choose a size, or tap "It has no size".')).toBeInTheDocument(); // beside the size, where it is fixed
    expect(within(region).getByLabelText("Size")).toHaveAccessibleDescription(/Choose a size/);
  });

  it("approve sends the newest revision after a pending edit", async () => {
    const { s } = setup();
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Name");
    await user.type(name, " 2");
    await user.click(screen.getByRole("button", { name: "Approve" })); // the blur and the click arrive together
    await waitFor(() => expect(s.calls.map((c) => c.path.split(" ")[0])).toEqual(["patch", "approve"]));
    expect(s.calls[1].body).toEqual({ revision: 2 });
    expect(await screen.findByRole("button", { name: "Reopen" })).toBeInTheDocument();
  });

  it("skip and reopen", async () => {
    const { s } = setup();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Skip" }));
    await user.click(await screen.findByRole("button", { name: "Reopen" }));
    expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(s.calls.map((c) => c.path.split(" ")[0])).toEqual(["skip", "reopen"]);
  });

  it("picks tags from the collection", async () => {
    const { s } = setup({ tags: [{ id: "t1", name: "Hardware" }] });
    const user = userEvent.setup();
    const tags = await screen.findByRole("group", { name: "Tags" });
    expect(await within(tags).findByRole("checkbox", { name: "Hardware" })).toBeChecked();
    await user.click(await within(tags).findByRole("checkbox", { name: "Garden" }));
    await waitFor(() => expect(patches(s)[0].body).toEqual({ revision: 1, tags: ["t1", "t2"] }));
  });

  it("a save that failed says why and can be reopened", async () => {
    setup({ state: "save_failed", problem: "Homebox is not reachable." });
    expect(await screen.findByText("Homebox is not reachable.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reopen" })).toBeInTheDocument();
  });

  it("hostile names are plain text", async () => {
    const { container } = setup({ name: '<img src=x onerror="alert(1)">', tags: [{ id: "t9", name: "<b>x</b>" }] });
    expect(await screen.findByDisplayValue('<img src=x onerror="alert(1)">')).toBeInTheDocument();
    expect(await screen.findByRole("checkbox", { name: "<b>x</b>" })).toBeInTheDocument();
    expect(container.querySelector("img[src=x], b")).toBeNull();
  });

  it("closing the editor sends what was not sent yet", async () => {
    const { s } = setup();
    const user = userEvent.setup();
    const area = await screen.findByRole("group", { name: /Crop/ });
    area.focus();
    await user.keyboard("{Shift>}{ArrowLeft}{/Shift}"); // a crop change, still waiting for its pause
    await user.click(screen.getByRole("button", { name: "close editor" }));
    await waitFor(() => expect(patches(s)).toHaveLength(1));
    expect(patches(s)[0].body).toEqual({ revision: 1, crop: [0, 0, 0.99, 1] });
    const typed = setup();
    const name = await screen.findAllByLabelText("Name");
    await user.type(name[name.length - 1], "x");
    await user.click(screen.getAllByRole("button", { name: "close editor" })[1]);
    await waitFor(() => expect(patches(typed.s)).toHaveLength(1));
  });

  it("a size refusal takes focus to the size field", async () => {
    const { s } = setup({ checks: ["size_needed"] });
    const user = userEvent.setup();
    s.refuse = { status: 422, code: "needs_size", message: "Choose a size." };
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByLabelText("Size")).toHaveFocus());
  });

  it("an approved item says it is not saved yet, and says it out loud only when approved here", async () => {
    const { s } = setup();
    const user = userEvent.setup();
    expect(screen.queryByText("Approved. Not saved yet.")).not.toBeInTheDocument();
    const approve = await screen.findByRole("button", { name: "Approve" });
    s.drafts = [{ ...s.drafts[0], state: "approved", revision: 2 }];
    await user.click(approve);
    const said = await screen.findByText("Approved. Not saved yet.");
    expect(said).toHaveAttribute("role", "status");
    expect(said).toHaveAttribute("aria-live", "polite");
  });

  it("an item found approved shows the same line without announcing it", async () => {
    setup({ state: "approved" });
    const said = await screen.findByText("Approved. Not saved yet.");
    expect(said).toHaveAttribute("aria-live", "off");
  });

  it("an item being read again says so", async () => {
    setup({}, [], true);
    expect(await screen.findByText(/being read again/i)).toBeInTheDocument();
  });

  it("a change that could not be sent when the editor closed is reported, not dropped", async () => {
    const { s } = setup({ state: "approved" });
    const user = userEvent.setup();
    const name = await screen.findByLabelText("Name");
    await user.type(name, "x");
    s.conflict = true;
    fireEvent.click(screen.getByRole("button", { name: "close editor" })); // Escape: the field is not blurred first
    await waitFor(() => expect(lost).toEqual(["Your change to Wood screws wasn't saved."]));
  });

  it("a quantity that is not a number is reported when the editor closes", async () => {
    setup();
    const user = userEvent.setup();
    const qty = await screen.findByLabelText("How many");
    await user.clear(qty);
    await user.type(qty, "0");
    fireEvent.click(screen.getByRole("button", { name: "close editor" }));
    await waitFor(() => expect(lost).toHaveLength(1));
  });

  it("a draft that is saving shows why it waits, and can be reopened", async () => {
    const { s } = setup({ state: "saving", problem: "Reconnect Homebox." });
    const user = userEvent.setup();
    expect(await screen.findByRole("status", { name: "" })).toHaveTextContent("Reconnect Homebox.");
    s.refuse = { status: 409, code: "draft_locked", message: "It is being saved." };
    await user.click(screen.getByRole("button", { name: "Reopen" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("It is being saved.");
  });
});

describe("duplicates, new tags and existing items", () => {
  const dup = { kind: "homebox" as const, id: "i1", name: "Claw hammer", why: "serial" as const, url: null };
  const hit = { id: "i1", name: "Claw hammer", place: "Garage", url: null };
  const targets = (s: ReturnType<typeof fakeDrafts>) => s.calls.filter((c) => c.path.startsWith("target"));

  it("it's different clears the notice", async () => {
    const { s } = setup({ duplicates: [dup], checks: ["duplicate"] });
    const user = userEvent.setup();
    const notice = await screen.findByText(/Might already be in Homebox:/);
    const approve = screen.getByRole("button", { name: "Approve" });
    expect(notice.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // above Approve
    await user.click(screen.getByRole("button", { name: "It's different" }));
    await waitFor(() => expect(screen.queryByText(/Might already be in Homebox:/)).not.toBeInTheDocument());
    expect(patches(s)[0].body).toEqual({ revision: 1, dup_action: "different" });
  });

  it("add photos to it opens the picker with the match", async () => {
    const { s } = setup({ duplicates: [dup], checks: ["duplicate"], quantity: 3 });
    s.items = [hit];
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add photos to it" }));
    const picker = screen.getByRole("group", { name: "Add to an item in Homebox" });
    expect(within(picker).getByRole("searchbox", { name: "Search Homebox" })).toHaveValue("Claw hammer");
    await user.click(within(picker).getByRole("button", { name: /Claw hammer/ })); // the match is there before any search answers
    await waitFor(() => expect(targets(s)).toHaveLength(1));
    expect(targets(s)[0].body).toEqual({ revision: 1, item_id: "i1", add_quantity: false });
    expect(await screen.findByText("Adds photos to Claw hammer")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Add to an item in Homebox" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Might already be in Homebox:/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add it as a new item instead" }));
    await waitFor(() => expect(targets(s)).toHaveLength(2));
    expect(targets(s)[1].body).toEqual({ revision: 2, item_id: null, add_quantity: false });
    await waitFor(() => expect(screen.queryByText(/Adds photos to/)).not.toBeInTheDocument());
  });

  it("focus goes back to the control that opened the picker", async () => {
    const { s } = setup({ duplicates: [dup], checks: ["duplicate"] });
    s.items = [hit];
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add photos to it" }));
    expect(screen.queryByText(/Might already be in Homebox:/)).not.toBeInTheDocument(); // not left beside the picker
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Add photos to it" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Add photos to it" }));
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Add photos to it" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Add photos to it" }));
    await user.click(screen.getByRole("button", { name: /Claw hammer/ }));
    await screen.findByText("Adds photos to Claw hammer");
    expect(screen.getByRole("button", { name: "Choose another item" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Choose another item" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Choose another item" })).toHaveFocus();
  });

  it("focus returns to Add to an item in Homebox after Cancel", async () => {
    setup();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add to an item in Homebox" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Add to an item in Homebox" })).toHaveFocus();
  });

  it("says plainly that saving has begun when the target is refused", async () => {
    const { s } = setup({ duplicates: [dup], checks: ["duplicate"] });
    s.items = [hit];
    s.refuseTarget = { status: 409, code: "draft_locked", message: "Saving this item has started. Finish saving, then change it there." };
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add photos to it" }));
    await user.click(screen.getByRole("button", { name: /Claw hammer/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Saving this item has started. Finish saving, then change it there.");
    expect(screen.queryByText(/Adds photos to/)).not.toBeInTheDocument();
  });

  it("new tags show as new and can be removed", async () => {
    const { s } = setup({ new_tags: ["Seasonal", "Fragile"], checks: ["new_tag"] });
    const user = userEvent.setup();
    const list = await screen.findByRole("list", { name: "New tags" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("Seasonal")).toBeInTheDocument();
    expect(within(list).getAllByText("new")).toHaveLength(2);
    await user.click(within(list).getByRole("button", { name: "Remove new tag Seasonal" }));
    await waitFor(() => expect(patches(s)).toHaveLength(1));
    expect(patches(s)[0].body).toEqual({ revision: 1, new_tags: ["Fragile"] });
    await waitFor(() => expect(within(screen.getByRole("list", { name: "New tags" })).queryByText("Seasonal")).not.toBeInTheDocument());
  });
});

