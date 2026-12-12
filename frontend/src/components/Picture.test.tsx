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
