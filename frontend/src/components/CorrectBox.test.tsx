import { render as plain, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { draft } from "../test/drafts.ts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { CorrectBox } from "./CorrectBox.tsx";

const render = (ui: ReactElement, client = new QueryClient()) =>
  plain(ui, { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });

describe("the correct box", () => {
  it("correct sends words and shows correcting", async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    const { rerender } = render(<CorrectBox draft={draft("g", "Wood screws")} onSend={onSend} />);
    await user.click(screen.getByRole("button", { name: "Tell AI what's wrong" }));
    const box = screen.getByRole("textbox", { name: "What's wrong?" });
    expect(box).toHaveAttribute("maxlength", "500");
    expect(screen.getByRole("button", { name: "Send correction" })).toHaveAttribute("aria-disabled", "true"); // nothing typed
    await user.type(box, "These are bolts, not screws");
    await user.click(screen.getByRole("button", { name: "Send correction" }));
    expect(onSend).toHaveBeenCalledWith("These are bolts, not screws");
    rerender(<CorrectBox draft={draft("g", "Wood screws", { correcting: true })} onSend={onSend} />);
    expect(screen.getByRole("status")).toHaveTextContent("Correcting…");
    expect(screen.queryByRole("button", { name: "Tell AI what's wrong" })).not.toBeInTheDocument();
  });

  it("says a refusal and keeps the words", async () => {
    const user = userEvent.setup();
    render(<CorrectBox draft={draft("g", "Nuts")} onSend={vi.fn().mockRejectedValue(new Error("This item is already being corrected."))} />);
    await user.click(screen.getByRole("button", { name: "Tell AI what's wrong" }));
    await user.type(screen.getByRole("textbox", { name: "What's wrong?" }), "Wing nuts");
    await user.click(screen.getByRole("button", { name: "Send correction" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already being corrected");
    expect(screen.getByRole("textbox", { name: "What's wrong?" })).toHaveValue("Wing nuts");
  });

  it("cancel puts focus back on the button that opened it", async () => {
    const user = userEvent.setup();
    render(<CorrectBox draft={draft("g", "Nuts")} onSend={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Tell AI what's wrong" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Tell AI what's wrong" })).toHaveFocus();
  });

  it("focus goes back to the button when the correction is done", async () => {
    const user = userEvent.setup();
    const sent = vi.fn(async () => {
      // The server's answer puts the item into correcting before the call returns.
      rerender(<CorrectBox draft={draft("g", "Nuts", { correcting: true })} onSend={sent} />);
    });
    const { rerender } = render(<CorrectBox draft={draft("g", "Nuts")} onSend={sent} />);
    await user.click(screen.getByRole("button", { name: "Tell AI what's wrong" }));
    await user.type(screen.getByRole("textbox", { name: "What's wrong?" }), "Wing nuts");
    await user.click(screen.getByRole("button", { name: "Send correction" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveFocus());
    rerender(<CorrectBox draft={draft("g", "Wing nuts")} onSend={sent} />);
    expect(screen.getByRole("button", { name: "Tell AI what's wrong" })).toHaveFocus();
  });

  it("keeps unsent words when the editor is made again, without taking focus", async () => {
    const user = userEvent.setup();
    const client = new QueryClient();
    const first = render(<CorrectBox draft={draft("g", "Nuts")} onSend={vi.fn()} />, client);
    await user.click(screen.getByRole("button", { name: "Tell AI what's wrong" }));
    await user.type(screen.getByLabelText("What's wrong?"), "It is brass");
    first.unmount();
    const second = render(<CorrectBox draft={draft("g", "Nuts")} onSend={vi.fn()} />, client);
    expect(screen.getByLabelText("What's wrong?")).toHaveValue("It is brass");
    expect(screen.getByLabelText("What's wrong?")).not.toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    second.unmount();
    render(<CorrectBox draft={draft("g", "Nuts")} onSend={vi.fn()} />, client);
    expect(screen.queryByLabelText("What's wrong?")).toBeNull(); // cancelled: forgotten
  });
});
