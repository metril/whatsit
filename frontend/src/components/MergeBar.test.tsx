import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MergeBar } from "./MergeBar.tsx";

const pick = (name: string) => ({ id: `d-${name}`, name });

describe("the merge bar", () => {
  it("merge keeps the first chosen and says so", async () => {
    const onMerge = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(<MergeBar picks={[pick("Washers"), pick("Nuts"), pick("Bolts")]} onMerge={onMerge} onDone={() => {}} />);
    expect(screen.getByText("Keeping Washers, the first you chose.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Merge 3" }));
    expect(onMerge).toHaveBeenCalledTimes(1);
  });

  it("asks for a second item before it merges", () => {
    render(<MergeBar picks={[pick("Washers")]} onMerge={vi.fn()} onDone={() => {}} />);
    expect(screen.getByRole("button", { name: "Merge 1" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Choose two or more items.")).toBeInTheDocument();
  });

  it("hostile corrected names are plain text", () => {
    const evil = `<img src=x onerror="alert(1)">`;
    const { container } = render(<MergeBar picks={[pick(evil), pick("Nuts")]} onMerge={vi.fn()} onDone={() => {}} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(`Keeping ${evil}, the first you chose.`)).toBeInTheDocument();
  });

  it("says a refusal", async () => {
    const user = userEvent.setup();
    render(<MergeBar picks={[pick("A"), pick("B")]} onMerge={vi.fn().mockRejectedValue(new Error("Someone changed one of these."))} onDone={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Merge 2" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Someone changed one of these.");
  });

  it("the message sits in a live region that was there first", () => {
    const { container } = render(<MergeBar picks={[pick("A"), pick("B")]} onMerge={vi.fn()} onDone={() => {}} />);
    expect(container.querySelector("[role=status]")).toHaveTextContent("Keeping A, the first you chose.");
  });
});
