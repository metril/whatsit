import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import { renderApp, where } from "../test/utils.tsx";
import { admin, configuredSettings, fakeBackend, member } from "../test/backend.ts";

describe("Home", () => {
  it("home lists only unfinished connections", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.paperless_url = null;
    b.connections = {
      homebox: { server_configured: true, connected: true, account: "ada" },
      paperless: { server_configured: false, connected: false, account: null },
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
      homebox: { server_configured: true, connected: true, account: "ada" },
      paperless: { server_configured: true, connected: true, account: "ada" },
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
