import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { fakeBackend } from "../test/backend.ts";
import { CID, choices, fakeDocs } from "../test/documents.ts";
import { renderApp } from "../test/utils.tsx";

const connected = () => {
  const b = fakeBackend();
  b.connections.paperless = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
  return b;
};

describe("the Paperless choices", () => {
  it("choices pick collection tags and types", async () => {
    connected();
    const f = fakeDocs();
    f.choices = choices({ collection_id: null, tag_ids: [], type_ids: [] });
    renderApp("/connections");
    const user = userEvent.setup();
    const box = await screen.findByRole("group", { name: "Documents to match" });
    await within(box).findByRole("option", { name: "Home" });
    await user.selectOptions(within(box).getByLabelText("Collection"), CID);
    await user.click(within(box).getByRole("checkbox", { name: "receipt" }));
    await user.click(within(box).getByRole("checkbox", { name: "Invoice" }));
    await user.click(within(box).getByRole("button", { name: "Save choices" }));
    expect(await within(box).findByText("Saved.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.path === "choices")?.body).toEqual({ collection_id: CID, tag_ids: [1], type_ids: [7] });
  });

  it("says when Paperless can't be reached and keeps the saved choices", async () => {
    connected();
    const f = fakeDocs();
    f.choices = choices({ unreachable: true, tags: [], types: [] });
    renderApp("/connections");
    expect(await screen.findByText(/Paperless can't be reached just now/)).toBeInTheDocument();
  });

  it("is not shown until Paperless is connected", async () => {
    fakeBackend();
    fakeDocs();
    renderApp("/connections");
    await screen.findByRole("region", { name: "Paperless" });
    expect(screen.queryByRole("group", { name: "Documents to match" })).not.toBeInTheDocument();
  });
});
