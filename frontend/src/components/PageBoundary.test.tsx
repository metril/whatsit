import { render, screen, waitFor } from "@testing-library/react";
import { lazy, Suspense } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { reloadOnce } from "../lib/reload.ts";
import { PageBoundary } from "./PageBoundary.tsx";

afterEach(() => sessionStorage.clear());

describe("PageBoundary", () => {
  it("a page that fails to load asks for a fresh copy", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
    const Gone = lazy(() => Promise.reject(new Error("Failed to fetch dynamically imported module")));
    render(
      <PageBoundary>
        <Suspense fallback={<p>Loading</p>}>
          <Gone />
        </Suspense>
      </PageBoundary>,
    );
    const head = await screen.findByRole("heading", { name: "This page needs a fresh copy." });
    await waitFor(() => expect(head).toHaveFocus());
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
    quiet.mockRestore();
  });

  it("reloads by itself once, never twice", () => {
    const go = vi.fn();
    expect(reloadOnce(go)).toBe(true);
    expect(reloadOnce(go)).toBe(false);
    expect(go).toHaveBeenCalledTimes(1);
  });
});
