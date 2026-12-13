import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Duplicate } from "../api/types.ts";
import { DuplicateNotice } from "./DuplicateNotice.tsx";

const hb = (over: Partial<Duplicate> = {}): Duplicate => ({ kind: "homebox", id: "i1", name: "Claw hammer", why: "serial", url: "https://homebox.example.com/item/i1", ...over });

describe("the duplicate notice", () => {
  it("duplicate shows why and three answers", async () => {
    const user = userEvent.setup();
    const on = { onDifferent: vi.fn(), onAddPhotos: vi.fn() };
    const { rerender } = render(<DuplicateNotice duplicates={[hb()]} {...on} />);
    expect(screen.getByText(/Might already be in Homebox:/)).toHaveTextContent("Might already be in Homebox: Claw hammer (same serial)");
    expect(screen.getByRole("link", { name: "Open in Homebox" })).toHaveAttribute("href", "https://homebox.example.com/item/i1");
    await user.click(screen.getByRole("button", { name: "Add photos to it" }));
    expect(on.onAddPhotos).toHaveBeenCalledWith(expect.objectContaining({ id: "i1" }));
    await user.click(screen.getByRole("button", { name: "It's different" }));
    expect(on.onDifferent).toHaveBeenCalledTimes(1);
    rerender(<DuplicateNotice duplicates={[hb({ why: "model" })]} {...on} />);
    expect(screen.getByText(/same model/)).toBeInTheDocument();
    rerender(<DuplicateNotice duplicates={[hb({ why: "name" })]} {...on} />);
    expect(screen.getByText(/similar name/)).toBeInTheDocument();
    // a match on this sheet cannot be added to: only "It's different"
    rerender(<DuplicateNotice duplicates={[hb({ kind: "draft", url: null, name: "Spirit level" })]} {...on} />);
    expect(screen.getByText(/Also on this sheet:/)).toHaveTextContent("Also on this sheet: Spirit level");
    expect(screen.queryByRole("button", { name: "Add photos to it" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open in Homebox" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "It's different" })).toBeInTheDocument();
  });

  it("hostile duplicate names are plain text", () => {
    const evil = '<img src=x onerror="alert(1)"><b>x</b>';
    const { container } = render(<DuplicateNotice duplicates={[hb({ name: evil, url: "javascript:alert(1)" }), hb({ kind: "draft", id: "d2", name: evil, url: null })]} onDifferent={() => {}} onAddPhotos={() => {}} />);
    expect(container.querySelector("img, b")).toBeNull();
    expect(screen.getAllByText(new RegExp(evil.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))).length).toBeGreaterThan(0);
    for (const a of container.querySelectorAll("a")) expect(a.getAttribute("href")).not.toMatch(/^javascript:/i);
  });
});
