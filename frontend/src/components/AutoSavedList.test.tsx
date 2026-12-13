import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { draft } from "../test/drafts.ts";
import { server } from "../test/server.ts";
import { AutoSavedList } from "./AutoSavedList.tsx";

const saved = (name: string, over = {}) => draft("g", name, { state: "saved", auto: true, can_undo: true, homebox_url: "https://homebox.example.com/item/1", ...over });

describe("the auto-saved list", () => {
  it("auto-saved items listed with undo", async () => {
    const user = userEvent.setup();
    const seen: unknown[] = [];
    server.use(http.post("/api/v1/drafts/:did/undo", async ({ request }) => (seen.push(await request.json()), HttpResponse.json(draft("g", "Hammer", { revision: 3 })))));
    const onUndone = vi.fn();
    const drafts = [saved("Hammer"), saved("Level", { can_undo: false }), draft("g", "By hand", { state: "saved" }), draft("g", "Waiting", { auto: true, state: "approved" })];
    render(<AutoSavedList drafts={drafts} onUndone={onUndone} />);
    expect(screen.getByRole("heading", { name: "Auto-saved (2)" })).toBeInTheDocument();
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByRole("link", { name: /Hammer/ })).toBeInTheDocument();
    expect(within(rows[1]).queryByRole("button", { name: /Undo/ })).not.toBeInTheDocument(); // changed since: not offered
    await user.click(within(rows[0]).getByRole("button", { name: "Undo Hammer" }));
    expect(seen).toEqual([{ revision: 1 }]);
    expect(await screen.findByRole("status")).toHaveTextContent("Hammer was taken back out of Homebox.");
    expect(onUndone).toHaveBeenCalled();
  });

  it("is not there without auto-saved items", () => {
    render(<AutoSavedList drafts={[draft("g", "A")]} onUndone={() => {}} />);
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });
});
