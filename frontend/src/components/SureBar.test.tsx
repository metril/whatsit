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

  it("says what is left to review when nothing is sure, with a Review button", async () => {
    const onReview = vi.fn();
    const user = userEvent.setup();
    const { rerender } = render(<SureBar drafts={many(2, { sure: false })} onApprove={vi.fn()} onReview={onReview} />);
    expect(screen.getByText("2 to review")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review" }));
    expect(onReview).toHaveBeenCalledTimes(1);
    rerender(<SureBar drafts={many(2, { sure: false })} onApprove={vi.fn()} />); // no Review while a merge is chosen
    expect(screen.getByText("2 to review")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review" })).not.toBeInTheDocument();
  });

  it("is not there when nothing is ready", () => {
    const { container } = render(<SureBar drafts={[draft("g", "Done", { state: "approved", sure: true })]} onApprove={vi.fn()} onReview={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("puts Review beside the ones that need a look", () => {
    render(<SureBar drafts={[...many(2, { sure: true }), ...many(1, { sure: false })]} onApprove={vi.fn()} onReview={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Approve 2 sure" })).toBeInTheDocument();
    expect(screen.getByText("1 needs a look")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review" })).toBeInTheDocument();
  });

  it("says a failure", async () => {
    const user = userEvent.setup();
    render(<SureBar drafts={many(1, { sure: true })} onApprove={vi.fn().mockRejectedValue(new Error("No signal."))} />);
    await user.click(screen.getByRole("button", { name: "Approve 1 sure" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No signal.");
  });
});
