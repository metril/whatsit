import { render, screen, waitFor } from "@testing-library/react";
import { lazy, Suspense } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Link, Route, Routes } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { lazyPage } from "../lib/lazyPage.ts";
import { reloadOnce } from "../lib/reload.ts";
import { PageBoundary } from "./PageBoundary.tsx";

afterEach(() => sessionStorage.clear());

describe("PageBoundary", () => {
  it("a page that fails to load asks for a fresh copy", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
    const Gone = lazy(() => Promise.reject(new Error("Failed to fetch dynamically imported module")));
    render(
      <MemoryRouter>
        <PageBoundary>
          <Suspense fallback={<p>Loading</p>}>
            <Gone />
          </Suspense>
        </PageBoundary>
      </MemoryRouter>,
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

  it("clears when the person goes to another page", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
    const Gone = lazy(() => Promise.reject(new Error("x")));
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={["/a"]}>
        <Link to="/b">Other</Link>
        <PageBoundary>
          <Routes>
            <Route path="/a" element={<Suspense fallback={null}><Gone /></Suspense>} />
            <Route path="/b" element={<p>Fine page</p>} />
          </Routes>
        </PageBoundary>
      </MemoryRouter>,
    );
    await screen.findByRole("heading", { name: "This page needs a fresh copy." });
    await user.click(screen.getByRole("link", { name: "Other" }));
    expect(await screen.findByText("Fine page")).toBeInTheDocument();
    quiet.mockRestore();
  });

  it("a page that loads clears the reload guard, so a later update reloads again", async () => {
    const go = vi.fn();
    reloadOnce(go);
    const Ok = lazyPage(() => Promise.resolve({ Ok: () => <p>Loaded</p> }), "Ok");
    render(<Suspense fallback={null}><Ok /></Suspense>);
    await screen.findByText("Loaded");
    expect(reloadOnce(go)).toBe(true);
  });

  it("rejected page import leaves the reload guard set", async () => {
    const go = vi.fn();
    reloadOnce(go);
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const Gone = lazyPage(() => Promise.reject(new Error("Failed to fetch dynamically imported module")), "Gone");
    render(<MemoryRouter><PageBoundary><Suspense fallback={null}><Gone /></Suspense></PageBoundary></MemoryRouter>);
    await screen.findByRole("heading", { name: "This page needs a fresh copy." });
    expect(reloadOnce(go), "the guard stays set").toBe(false);
    quiet.mockRestore();
  });

  it("a file that never arrived (the error was held back for a reload) does not clear the reload guard", async () => {
    const go = vi.fn();
    reloadOnce(go); // the reload that is under way
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const Gone = lazyPage(() => Promise.resolve(undefined as never), "Gone");
    render(<MemoryRouter><PageBoundary><Suspense fallback={null}><Gone /></Suspense></PageBoundary></MemoryRouter>);
    await screen.findByRole("heading", { name: "This page needs a fresh copy." });
    expect(reloadOnce(go), "no second reload: the guard stays set").toBe(false);
    quiet.mockRestore();
  });
});
