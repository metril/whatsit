import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Draft, DraftState } from "../api/types.ts";
import { draft } from "../test/drafts.ts";
import { SaveBar } from "./SaveBar.tsx";

const many = (states: DraftState[]): Draft[] => states.map((state, i) => draft("g", `Thing ${i}`, { state }));

describe("the save bar", () => {
  it("is not there until something is approved", () => {
    const { container } = render(<SaveBar drafts={many(["ready", "skipped", "saved"])} onSave={async () => {}} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(container.querySelector(".save-bar")).toBeNull();
  });

  it("save bar counts, announces once, and retries failures", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    const { rerender } = render(<SaveBar drafts={many(["approved", "approved", "approved", "approved", "approved"])} onSave={onSave} />);
    await user.click(screen.getByRole("button", { name: "Save 5 to Homebox" }));
    expect(onSave).toHaveBeenCalledTimes(1);
    const live = screen.getByRole("status");
    expect(live).toHaveAttribute("aria-live", "polite");
    expect(live).toHaveTextContent("");
    rerender(<SaveBar drafts={many(["saved", "saved", "saving", "approved", "approved"])} onSave={onSave} />);
    expect(screen.getByText("Saving 3 of 5…")).toBeInTheDocument(); // the one being saved now
    expect(live).toHaveTextContent(""); // progress is not read out
    rerender(<SaveBar drafts={many(["saved", "saved", "saved", "saved", "save_failed"])} onSave={onSave} />);
    expect(screen.getByText("1 didn't save")).toBeInTheDocument();
    expect(live).toHaveTextContent("1 didn't save"); // a failure is read out too
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onSave).toHaveBeenCalledTimes(2);
    rerender(<SaveBar drafts={many(["saved", "saved", "saved", "saved", "saved"])} onSave={onSave} />);
    expect(live).toHaveTextContent("5 saved to Homebox");
    rerender(<SaveBar drafts={many(["saved", "saved", "saved", "saved", "saved"])} onSave={onSave} />);
    expect(screen.getAllByText("5 saved to Homebox")).toHaveLength(1); // said once, in the one place that is read out
  });

  it("never says saved when nothing was", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<SaveBar drafts={many(["approved"])} onSave={async () => {}} />);
    rerender(<SaveBar drafts={many(["ready"])} onSave={async () => {}} />); // approved, then reopened
    expect(screen.queryByText(/saved to Homebox/)).not.toBeInTheDocument();
    rerender(<SaveBar drafts={many(["approved", "approved"])} onSave={async () => {}} />);
    await user.click(screen.getByRole("button", { name: "Save 2 to Homebox" }));
    rerender(<SaveBar drafts={many(["saved", "ready"])} onSave={async () => {}} />); // one saved, one reopened
    expect(screen.getByRole("status")).toHaveTextContent("1 saved to Homebox");
  });

  it("offers Save for a draft approved while a batch was saving", async () => {
    const user = userEvent.setup();
    const onSave = async () => {};
    const { rerender } = render(<SaveBar drafts={many(["approved", "approved", "ready"])} onSave={onSave} />);
    await user.click(screen.getByRole("button", { name: "Save 2 to Homebox" }));
    rerender(<SaveBar drafts={many(["saving", "saving", "approved"])} onSave={onSave} />); // the third approved mid-save
    expect(screen.queryByRole("button", { name: /to Homebox/ })).not.toBeInTheDocument();
    rerender(<SaveBar drafts={many(["saved", "saved", "approved"])} onSave={onSave} />); // the server took only the first two
    expect(screen.getByRole("button", { name: "Save 1 to Homebox" })).toBeInTheDocument();
    expect(screen.queryByText(/^Saving/)).not.toBeInTheDocument();
  });

  it("says why a press did nothing", async () => {
    const user = userEvent.setup();
    render(<SaveBar drafts={many(["approved"])} onSave={() => Promise.reject(new Error("The server can't be reached."))} />);
    await user.click(screen.getByRole("button", { name: "Save 1 to Homebox" }));
    expect(await screen.findByText("The server can't be reached.")).toBeInTheDocument();
  });
});
