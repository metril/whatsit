import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { draft } from "../test/drafts.ts";
import { server } from "../test/server.ts";
import { AutoSavedList } from "./AutoSavedList.tsx";
import { UndoDialog } from "./UndoDialog.tsx";

describe("the undo dialog", () => {
  it("undo of a changed item shows what changed", async () => {
    const user = userEvent.setup();
    const seen: unknown[] = [];
    server.use(
      http.post("/api/v1/drafts/:did/undo", async ({ request }) => {
        const body = (await request.json()) as { anyway?: boolean };
        seen.push(body);
        if (!body.anyway) {
          return HttpResponse.json({ error: { code: "item_changed", message: "changed", changes: [{ field: "name", saved: "Hammer", now: "Big hammer" }, { field: "quantity", saved: 1, now: 2 }] } }, { status: 409 });
        }
        return HttpResponse.json(draft("g", "Hammer"));
      }),
    );
    const onUndone = vi.fn();
    render(<AutoSavedList drafts={[draft("g", "Hammer", { state: "saved", auto: true, can_undo: true })]} onUndone={onUndone} />);
    const opener = screen.getByRole("button", { name: "Undo Hammer" });
    await user.click(opener);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Changed in Homebox since saving: name, quantity. Delete anyway?");
    expect(dialog).toHaveTextContent("Hammer");
    expect(dialog).toHaveTextContent("Big hammer");
    expect(onUndone).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect(seen).toEqual([{ revision: 1 }]);
    await user.click(opener);
    await user.click(await screen.findByRole("button", { name: "Delete anyway" }));
    expect(seen).toEqual([{ revision: 1 }, { revision: 1 }, { revision: 1, anyway: true }]);
    expect(onUndone).toHaveBeenCalled();
  });

  it("an unfinished undo says so and refreshes the list", async () => {
    const user = userEvent.setup();
    server.use(
      http.post("/api/v1/drafts/:did/undo", () =>
        HttpResponse.json({ error: { code: "undo_incomplete", message: "Taken out of Homebox. Its photos are kept here." } }, { status: 409 }),
      ),
    );
    const onUndone = vi.fn();
    render(<AutoSavedList drafts={[draft("g", "Hammer", { state: "saved", auto: true, can_undo: true })]} onUndone={onUndone} />);
    await user.click(screen.getByRole("button", { name: "Undo Hammer" }));
    expect(await screen.findByText("Taken out of Homebox. Its photos are kept here.")).toBeInTheDocument();
    expect(onUndone).toHaveBeenCalled();
  });

  it("shows plain text only", () => {
    render(<UndoDialog name="X" changes={[{ field: "name", saved: "<b>a</b>", now: null }]} busy={false} onDelete={() => {}} onKeep={() => {}} />);
    expect(screen.getByText(/<b>a<\/b>/)).toBeInTheDocument();
  });
});
