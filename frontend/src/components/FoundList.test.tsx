import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { FoundItem } from "../api/types.ts";
import { FoundList } from "./FoundList.tsx";

const item = (o: Partial<FoundItem> = {}): FoundItem => ({ id: "i1", name: "Red toolbox", place: ["Garage", "Shelf A"], reason: "Same red lid.", likely: true, url: "https://example.com/item/i1", ...o });

describe("FoundList", () => {
  it("shows place path first and likely chip", () => {
    render(<FoundList results={[item(), item({ id: "i2", name: "Blue bin", likely: false })]} />);
    const cards = screen.getAllByRole("listitem");
    expect(cards[0].firstElementChild).toHaveTextContent("Garage › Shelf A");
    expect(cards[0]).toHaveTextContent("Likely");
    expect(cards[1]).toHaveTextContent("Maybe");
    expect(screen.getAllByRole("link", { name: /Open in Homebox/ })[0]).toHaveAttribute("href", "https://example.com/item/i1");
  });

  it("place unknown when path empty", () => {
    render(<FoundList results={[item({ place: [], url: null })]} />);
    expect(screen.getByText("Place unknown")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open in Homebox/ })).not.toBeInTheDocument();
  });

  it("hostile reason is plain text", () => {
    const { container } = render(<FoundList results={[item({ reason: "<img src=x onerror=alert(1)><b>Bin 9</b>", name: "<script>x</script>" })]} />);
    expect(container.querySelector("img, b, script")).toBeNull();
    expect(screen.getByText("<img src=x onerror=alert(1)><b>Bin 9</b>")).toBeInTheDocument();
  });
});
