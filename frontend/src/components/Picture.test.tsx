import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Photo } from "../api/types.ts";
import { Picture, REMOVED } from "./Frame.tsx";

const photo: Photo = { id: "p1", group_id: "g1", state: "ready", width: 4, height: 3, taken_at: "2026-12-12T10:00:00Z", taken_by: "Ada", purged: true };

describe("a removed photo", () => {
  it("shows the sentence instead of a picture", () => {
    render(<Picture photo={photo} size="view" alt="Item 1" />);
    expect(screen.getByText(REMOVED)).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });
});

describe("a cropped picture", () => {
  it("scales and offsets the photo inside a clipped frame", () => {
    const ok: Photo = { ...photo, purged: false, width: 4, height: 2 };
    render(<Picture photo={ok} size="view" alt="Item" crop={[0.5, 0.5, 0.5, 0.5]} />);
    const img = screen.getByRole("img");
    expect(img.style.width).toBe("200%");
    expect(img.style.left).toBe("-100%");
    expect(img.style.top).toBe("-100%");
    expect((img.parentElement as HTMLElement).style.getPropertyValue("--aspect")).toBe("2");
  });
});
