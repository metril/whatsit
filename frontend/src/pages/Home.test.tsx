import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../test/server.ts";
import { renderApp, where } from "../test/utils.tsx";
import { admin, configuredSettings, fakeBackend, member } from "../test/backend.ts";

describe("Home", () => {
  it("home lists only unfinished connections, the optional ones apart", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.paperless_url = null;
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
      paperless: { server_configured: false, connected: false, account: null, needs_reconnect: false },
    };
    renderApp();
    const list = await screen.findByRole("list", { name: "Optional" });
    const items = within(list).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      expect.stringContaining("Set the Paperless address"),
      expect.stringContaining("Connect your Paperless account"),
    ]);
    expect(screen.queryByRole("list", { name: "Still to do" })).not.toBeInTheDocument(); // Homebox is connected: nothing blocks shooting
    expect(screen.queryByText(/Connect your Homebox/)).not.toBeInTheDocument();
  });

  it("admins see servers before their own accounts", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.homebox_url = null;
    b.connections.homebox.server_configured = false;
    renderApp();
    const items = within(await screen.findByRole("list", { name: "Still to do" })).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Set the Homebox address");
    expect(items.at(-1)).toHaveTextContent("Homebox account");
    expect(screen.queryByRole("link", { name: "Shoot" })).not.toBeInTheDocument();
  });

  it("with Homebox connected, offers Shoot and the recent shoots; Paperless and AI don't block it", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.ai.provider = null;
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
      paperless: { server_configured: true, connected: false, account: null, needs_reconnect: false },
    };
    const first = "00000000-0000-4000-8000-000000000001";
    server.use(
      http.get("/api/v1/sessions", () =>
        HttpResponse.json([
          { id: "5e550000-0000-4000-8000-000000000002", created_by: "Sam", created_at: "2026-12-11T09:00:00Z", finished: true, photo_count: 1, cover_photo_id: null, to_review: 0, to_save: 0 },
          { id: "5e550000-0000-4000-8000-000000000001", created_by: "Ada", created_at: "2026-12-12T10:00:00Z", finished: false, photo_count: 15, cover_photo_id: first, to_review: 0, to_save: 0, to_print: 0 },
        ]),
      ),
    );
    renderApp();
    expect(await screen.findByRole("link", { name: "Shoot" })).toHaveAttribute("href", "/shoot");
    const list = await screen.findByRole("list", { name: "Recent shoots" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Ada"); // newest first
    expect(rows[0]).toHaveTextContent("15 photos");
    expect(rows[1]).toHaveTextContent("Sam");
    expect(rows[1]).toHaveTextContent("1 photo");
    expect(within(rows[0]).getByRole("link")).toHaveAttribute("href", "/sessions/5e550000-0000-4000-8000-000000000001");
    expect(rows[0].querySelector("img")).toHaveAttribute("src", expect.stringContaining(`/photos/${first}/image?size=thumb`));
    const optional = within(screen.getByRole("list", { name: "Optional" })).getAllByRole("listitem");
    expect(optional.map((i) => i.textContent)).toEqual([expect.stringContaining("Choose an AI service"), expect.stringContaining("Connect your Paperless account")]);
    expect(screen.queryByText(/Shooting arrives/)).not.toBeInTheDocument();
  });

  it("shows what waits for review and for saving, only above zero", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    const row = { created_by: "Ada", finished: true, photo_count: 3, cover_photo_id: null };
    server.use(
      http.get("/api/v1/sessions", () =>
        HttpResponse.json([
          { ...row, id: "5e550000-0000-4000-8000-000000000002", created_at: "2026-12-12T10:00:00Z", to_review: 2, to_save: 1, to_print: 3 },
          { ...row, id: "5e550000-0000-4000-8000-000000000001", created_at: "2026-12-11T10:00:00Z", to_review: 0, to_save: 0, to_print: 0 },
        ]),
      ),
    );
    renderApp();
    const rows = within(await screen.findByRole("list", { name: "Recent shoots" })).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("2 to review");
    expect(rows[0]).toHaveTextContent("1 to save");
    expect(rows[0]).toHaveTextContent("3 labels to print");
    expect(rows[1]).not.toHaveTextContent("to review");
    expect(rows[1]).not.toHaveTextContent("to save");
    expect(rows[1]).not.toHaveTextContent("to print");
  });

  it("says nothing is shot yet when there are no sessions", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    server.use(http.get("/api/v1/sessions", () => HttpResponse.json([])));
    renderApp();
    expect(await screen.findByText(/Nothing shot yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Shoot" })).toBeInTheDocument();
  });

  it("still offers Shoot when the recent shoots can't be read", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    server.use(http.get("/api/v1/sessions", () => HttpResponse.error()));
    renderApp();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Shoot" })).toBeInTheDocument();
  });

  it("asks to reconnect Homebox but still offers Shoot", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: true };
    renderApp();
    expect(await screen.findByRole("link", { name: /Reconnect your Homebox account/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Shoot" })).toBeInTheDocument();
  });

  it("non-admins see no Settings link and /settings redirects home", async () => {
    fakeBackend({ me: { state: "signed_in", user: member } });
    renderApp("/settings");
    expect(await screen.findByRole("heading", { name: /Hello, Sam Member/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
    expect(where().pathname).toBe("/");
  });

  it("admins do see Settings", async () => {
    fakeBackend({ me: { state: "signed_in", user: admin } });
    renderApp();
    expect((await screen.findAllByRole("link", { name: "Settings" })).length).toBeGreaterThan(0);
  });
});

describe("Home before sign-in is set up", () => {
  it("starts with setting up sign-in and hides the personal connection steps", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.oidc.active = false;
    b.settings.homebox_url = null;
    renderApp();
    const list = await screen.findByRole("list", { name: "Still to do" });
    const items = within(list).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Set up sign-in");
    expect(within(items[0]).getByRole("link")).toHaveAttribute("href", "/settings");
    expect(items[1]).toHaveTextContent("Set the Homebox address");
    expect(screen.queryByText(/Connect your/)).not.toBeInTheDocument();
  });

  it("never says all connected while sign-in is not active", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.oidc.active = false;
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
      paperless: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
    };
    renderApp();
    const list = await screen.findByRole("list", { name: "Still to do" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(1);
    expect(screen.queryByText("All connected")).not.toBeInTheDocument();
  });

  it("does not offer the step once sign-in is active", async () => {
    fakeBackend();
    renderApp();
    await screen.findByRole("list", { name: "Still to do" });
    expect(screen.queryByText("Set up sign-in")).not.toBeInTheDocument();
  });
});

describe("Home links and failures", () => {
  it("the whole to-do row, arrow included, is the link", async () => {
    fakeBackend();
    renderApp();
    const link = await screen.findByRole("link", { name: /Connect your Homebox account/ });
    expect(link.closest("li")?.firstElementChild).toBe(link);
    expect(link).toHaveTextContent("→");
  });

  it("offers Retry when the server can't be reached and recovers", async () => {
    fakeBackend();
    server.use(http.get("/api/v1/me/connections", () => HttpResponse.error()));
    renderApp();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Loading" })).not.toBeInTheDocument();
    server.resetHandlers();
    fakeBackend();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("list", { name: "Still to do" })).toBeInTheDocument();
  });
});
