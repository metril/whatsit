import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Box } from "../api/types.ts";
import { photo } from "../test/sessions.ts";
import { CropBox } from "./CropBox.tsx";

/** Keeps the crop the way the editor does, so a second key press starts from the first. */
function Harness({ start, seen, photos = [photo(1)], photoId = photo(1).id, onUse = () => {} }: { start: Box | null; seen: (c: Box | null) => void; photos?: ReturnType<typeof photo>[]; photoId?: string | null; onUse?: (id: string) => void }) {
  const [crop, setCrop] = useState<Box | null>(start);
  return <CropBox photos={photos} photoId={photoId} crop={crop} onChange={(c) => (setCrop(c), seen(c))} onUsePhoto={onUse} />;
}

describe("the crop box", () => {
  it("crop moves and resizes by keyboard", async () => {
    const seen = vi.fn();
    const user = userEvent.setup();
    render(<Harness start={[0.2, 0.2, 0.4, 0.4]} seen={seen} />);
    const area = screen.getByRole("group", { name: /Crop/ });
    area.focus();
    await user.keyboard("{ArrowRight}{ArrowRight}{ArrowDown}");
    expect(seen).toHaveBeenLastCalledWith([0.22, 0.21, 0.4, 0.4]); // 1% a press
    await user.keyboard("{Shift>}{ArrowRight}{ArrowUp}{/Shift}");
    expect(seen).toHaveBeenLastCalledWith([0.22, 0.21, 0.41, 0.39]); // Shift resizes
    await user.keyboard("{ArrowLeft}".repeat(40));
    expect(seen).toHaveBeenLastCalledWith([0, 0.21, 0.41, 0.39]); // stays inside the photo
    await user.keyboard("{Shift>}{ArrowLeft}".repeat(1) + "{/Shift}" + "{Shift>}" + "{ArrowLeft}".repeat(60) + "{/Shift}");
    expect(seen.mock.lastCall![0][2]).toBeCloseTo(0.02, 5); // never smaller than 2%
  });

  it("whole photo and back to automatic", async () => {
    const seen = vi.fn();
    const user = userEvent.setup();
    render(<Harness start={[0.2, 0.2, 0.4, 0.4]} seen={seen} />);
    await user.click(screen.getByRole("button", { name: "Whole photo" }));
    expect(seen).toHaveBeenLastCalledWith([0, 0, 1, 1]);
    await user.click(screen.getByRole("button", { name: "Back to automatic" }));
    expect(seen).toHaveBeenLastCalledWith(null);
  });

  it("dragging the box moves it and a corner resizes it, and the frame is hidden from screen readers", () => {
    const seen = vi.fn();
    const { container } = render(<Harness start={[0.2, 0.2, 0.4, 0.4]} seen={seen} />);
    const svg = container.querySelector("svg.crop-frame")!;
    expect(svg).toHaveAttribute("aria-hidden", "true");
    const stage = container.querySelector(".crop-stage") as HTMLElement;
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 1000, right: 1000, bottom: 1000, x: 0, y: 0, toJSON: () => ({}) });
    const body = container.querySelector("[data-grab=move]") as HTMLElement;
    fireEvent.pointerDown(body, { clientX: 300, clientY: 300, pointerId: 1 });
    fireEvent.pointerMove(body, { clientX: 400, clientY: 350, pointerId: 1 });
    fireEvent.pointerUp(body, { clientX: 400, clientY: 350, pointerId: 1 });
    expect(seen).toHaveBeenLastCalledWith([0.3, 0.25, 0.4, 0.4]);
    const corner = container.querySelector("[data-grab=se]") as HTMLElement;
    fireEvent.pointerDown(corner, { clientX: 700, clientY: 650, pointerId: 2 });
    fireEvent.pointerMove(corner, { clientX: 800, clientY: 750, pointerId: 2 });
    fireEvent.pointerUp(corner, { clientX: 800, clientY: 750, pointerId: 2 });
    expect(seen).toHaveBeenLastCalledWith([0.3, 0.25, 0.5, 0.5]);
  });

  it("a group with several photos offers Use this photo", async () => {
    const use = vi.fn();
    const user = userEvent.setup();
    const two = [photo(1), photo(2)];
    render(<Harness start={null} seen={() => {}} photos={two} photoId={two[0].id} onUse={use} />);
    expect(screen.queryByRole("button", { name: "Use this photo" })).not.toBeInTheDocument(); // already this one
    await user.click(screen.getByRole("button", { name: "Next photo" }));
    await user.click(screen.getByRole("button", { name: "Use this photo" }));
    expect(use).toHaveBeenCalledWith(two[1].id);
  });

  it("shows no crop for a photo it does not have, instead of the one before", () => {
    const two = [photo(1), photo(2)];
    const { rerender } = render(<CropBox photos={[two[0]]} photoId={two[0].id} crop={null} onChange={() => {}} onUsePhoto={() => {}} followId={two[1].id} />);
    expect(screen.queryByRole("group", { name: /Crop/ })).not.toBeInTheDocument();
    rerender(<CropBox photos={two} photoId={two[0].id} crop={null} onChange={() => {}} onUsePhoto={() => {}} followId={two[1].id} />);
    expect(screen.getByRole("img", { name: "Photo 2 of 2" })).toBeInTheDocument(); // once it is made, it follows
  });
});
