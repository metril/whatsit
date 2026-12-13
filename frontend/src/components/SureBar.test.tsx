import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { draft } from "../test/drafts.ts";
import { SureBar } from "./SureBar.tsx";

const many = (n: number, over: Parameters<typeof draft>[2]) => Array.from({ length: n }, (_, i) => draft("g", `${over?.sure ? "Sure" : "Other"} ${i}`, over));

describe("the sure bar", () => {
  it("approve sure shows the count and the rest", async () => {
    const onApprove = vi.fn().mockResolvedValue({ approved: 7, left: 3 });
    const user = userEvent.setup();
    const drafts = [...many(7, { sure: true }), ...many(3, { sure: false }), draft("g", "Put aside", { state: "skipped" }), draft("g", "Done", { state: "approved", sure: true })];
    render(<SureBar drafts={drafts} onApprove={onApprove} />);
    expect(screen.getByRole("button", { name: "Approve 7 sure" })).toBeInTheDocument();
    expect(screen.getByText("3 need a look")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Approve 7 sure" }));
    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("status")).toHaveTextContent("7 approved. 3 need a look.");
  });

  it("is not there when nothing is sure, and says a failure", async () => {
    const { rerender } = render(<SureBar drafts={many(2, { sure: false })} onApprove={vi.fn()} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    const user = userEvent.setup();
    rerender(<SureBar drafts={many(1, { sure: true })} onApprove={vi.fn().mockRejectedValue(new Error("No signal."))} />);
    await user.click(screen.getByRole("button", { name: "Approve 1 sure" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No signal.");
  });
});
