import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../test/server.ts";
import { renderApp, where } from "../test/utils.tsx";
import { admin, configuredSettings, fakeBackend, member } from "../test/backend.ts";

describe("Home", () => {
  it("home lists only unfinished connections", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.paperless_url = null;
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
      paperless: { server_configured: false, connected: false, account: null, needs_reconnect: false },
    };
    renderApp();
    const list = await screen.findByRole("list", { name: "Still to do" });
    const items = within(list).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      expect.stringContaining("Set the Paperless address"),
      expect.stringContaining("Connect your Paperless account"),
    ]);
    expect(screen.queryByText(/Homebox/)).not.toBeInTheDocument();
  });

  it("admins see servers before their own accounts", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.homebox_url = null;
    b.connections.homebox.server_configured = false;
    renderApp();
    const items = within(await screen.findByRole("list", { name: "Still to do" })).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Set the Homebox address");
    expect(items.at(-1)).toHaveTextContent("Paperless account");
  });

  it("says shooting arrives next release when everything is connected", async () => {
    const b = fakeBackend();
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
      paperless: { server_configured: true, connected: true, account: "ada", needs_reconnect: false },
    };
    renderApp();
    expect(await screen.findByText(/Shooting arrives in the next release/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Still to do" })).not.toBeInTheDocument();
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
