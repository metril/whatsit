import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { isOff, renderApp, settle } from "../test/utils.tsx";
import { fakeBackend, member } from "../test/backend.ts";
import { server } from "../test/server.ts";

const panel = (name: string) => screen.getByRole("region", { name });

describe("Connections", () => {
  it("connect sends the token once and clears the input", async () => {
    const b = fakeBackend();
    renderApp("/connections");
    const user = userEvent.setup();
    const input = await within(await screen.findByRole("region", { name: "Homebox" })).findByLabelText("API key");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "off");
    await user.type(input, "secret-token");
    await user.click(within(panel("Homebox")).getByRole("button", { name: "Connect" }));
    expect(await within(panel("Homebox")).findByText("ada")).toBeInTheDocument();
    expect(b.count("PUT", "/me/connections/homebox")).toEqual([
      { method: "PUT", path: "/me/connections/homebox", body: { token: "secret-token" } },
    ]);
    expect(screen.queryByDisplayValue("secret-token")).not.toBeInTheDocument();
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("secret-token"); // only who is signed in is kept
  });

  it("failed connect shows the message and stays disconnected", async () => {
    const b = fakeBackend();
    b.connectResult = { ok: false, message: "Homebox said the key is not valid." };
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    await user.type(within(homebox).getByLabelText("API key"), "bad");
    await user.click(within(homebox).getByRole("button", { name: "Connect" }));
    expect(await within(homebox).findByText("Homebox said the key is not valid.")).toBeInTheDocument();
    expect(within(homebox).getByText("Not connected", { selector: ".pending-tag" })).toBeInTheDocument();
    expect(within(homebox).getByLabelText("API key")).toHaveValue("bad");
  });

  it("disconnect asks first", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    const trigger = within(homebox).getByRole("button", { name: "Disconnect" });
    await user.click(trigger);
    const dialog = await screen.findByRole("dialog");
    expect(b.count("DELETE", "/me/connections/homebox")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    expect(b.count("DELETE", "/me/connections/homebox")).toHaveLength(0);
    await user.click(trigger);
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(b.count("DELETE", "/me/connections/homebox")).toHaveLength(1));
    expect(await within(homebox).findByText("Not connected", { selector: ".pending-tag" })).toBeInTheDocument();
  });

  it("says where to create each key and handles an unset server", async () => {
    const b = fakeBackend();
    b.connections.paperless.server_configured = false;
    renderApp("/connections");
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    expect(within(homebox).getByText(/Profile, then API Keys/)).toBeInTheDocument();
    expect(within(panel("Paperless")).getByText(/Paperless address isn't set yet/)).toBeInTheDocument();
  });
});

describe("Connections before sign-in is set up", () => {
  it("points to Settings instead of the key fields", async () => {
    const b = fakeBackend();
    b.settings.oidc.active = false;
    renderApp("/connections");
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    expect(within(homebox).getByText(/Set up sign-in first, then connect your own account/)).toBeInTheDocument();
    expect(within(homebox).getByRole("link", { name: /Settings/ })).toHaveAttribute("href", "/settings");
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("API token")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Paperless" })).getByRole("link", { name: /Settings/ })).toBeInTheDocument();
  });
});

describe("Connections: focus, announcements, failures", () => {
  it("after connecting, focus moves to the panel heading and the result is announced", async () => {
    fakeBackend();
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    await user.type(within(homebox).getByLabelText("API key"), "k");
    await user.click(within(homebox).getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(within(homebox).getByRole("heading", { name: "Homebox" })).toHaveFocus());
    expect(within(homebox).getByRole("status")).toHaveTextContent("Connected to Homebox as ada.");
  });

  it("after disconnecting, focus lands on the panel heading and it is announced", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    await user.click(within(homebox).getByRole("button", { name: "Disconnect" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(within(homebox).getByRole("heading", { name: "Homebox" })).toHaveFocus());
    expect(within(homebox).getByRole("status")).toHaveTextContent("Disconnected from Homebox.");
  });

  it("admins are pointed to Settings when a server address is missing; members are told to ask", async () => {
    const b = fakeBackend();
    b.connections.paperless.server_configured = false;
    const first = renderApp("/connections");
    const link = await within(await screen.findByRole("region", { name: "Paperless" })).findByRole("link", { name: /Settings/ });
    expect(link).toHaveAttribute("href", "/settings");
    first.unmount();
    const m = fakeBackend({ me: { state: "signed_in", user: member } });
    m.connections.paperless.server_configured = false;
    renderApp("/connections");
    const panelEl = await screen.findByRole("region", { name: "Paperless" });
    expect(within(panelEl).getByText(/hasn't set the Paperless address/)).toBeInTheDocument();
    expect(within(panelEl).queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows Retry instead of a skeleton that never ends, then recovers", async () => {
    fakeBackend();
    server.use(http.get("/api/v1/me/connections", () => HttpResponse.error()));
    renderApp("/connections");
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Loading" })).not.toBeInTheDocument();
    server.resetHandlers();
    fakeBackend();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("region", { name: "Homebox" })).toBeInTheDocument();
  });

  it("a failed refresh keeps the panels and what was typed, with a notice and Retry", async () => {
    const b = fakeBackend();
    renderApp("/connections");
    const user = userEvent.setup();
    const paperless = await screen.findByRole("region", { name: "Paperless" });
    await user.type(within(paperless).getByLabelText("API token"), "typed-token");
    const homebox = screen.getByRole("region", { name: "Homebox" });
    await user.type(within(homebox).getByLabelText("API key"), "k");
    b.connectionsStatus = 503;
    await user.click(within(homebox).getByRole("button", { name: "Connect" }));
    expect(await screen.findByText("Connections are unavailable.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Paperless" })).getByLabelText("API token")).toHaveValue("typed-token");
  });
});

describe("Connections: focus is not stolen", () => {
  it("finishing a connect leaves focus alone when it moved to another field", async () => {
    const b = fakeBackend();
    const release = b.hold("PUT /me/connections/homebox");
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    await user.type(within(homebox).getByLabelText("API key"), "k");
    await user.click(within(homebox).getByRole("button", { name: "Connect" }));
    const other = within(screen.getByRole("region", { name: "Paperless" })).getByLabelText("API token");
    await user.click(other);
    release();
    await within(homebox).findByText("ada");
    expect(other).toHaveFocus();
  });
});

describe("Connections: disconnect runs once", () => {
  it("shows busy while disconnecting and can't be confirmed a second time", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: false };
    const release = b.hold("DELETE /me/connections/homebox");
    renderApp("/connections");
    const user = userEvent.setup();
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    const trigger = within(homebox).getByRole("button", { name: "Disconnect" });
    await user.click(trigger);
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(isOff(trigger)).toBe(true));
    await user.click(trigger);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    release();
    await within(homebox).findByText("Not connected", { selector: ".pending-tag" });
    await settle();
    expect(b.count("DELETE", "/me/connections/homebox")).toHaveLength(1);
  });
});

describe("Connections: a key Homebox turned down", () => {
  it("shows reconnect on Connections", async () => {
    const b = fakeBackend();
    b.connections.homebox = { server_configured: true, connected: true, account: "ada", needs_reconnect: true };
    renderApp("/connections");
    const homebox = await screen.findByRole("region", { name: "Homebox" });
    expect(within(homebox).getByText("Homebox no longer accepts this key. It may have expired. Create a new one and paste it here.")).toBeInTheDocument();
    expect(within(homebox).getByText("Needs a new key")).toBeInTheDocument();
    expect(within(homebox).getByText(/If you set no expiry, Homebox ends the key after 30 days\./)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(within(homebox).getByLabelText("API key"), "fresh-key");
    b.connections.homebox.needs_reconnect = false;
    await user.click(within(homebox).getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(within(panel("Homebox")).queryByText(/no longer accepts/)).not.toBeInTheDocument());
    expect(b.count("PUT", "/me/connections/homebox")[0].body).toEqual({ token: "fresh-key" });
  });

  it("does not ask Paperless-only people to reconnect", async () => {
    fakeBackend();
    renderApp("/connections");
    await screen.findByRole("region", { name: "Paperless" });
    expect(screen.queryByText(/no longer accepts/)).not.toBeInTheDocument();
  });
});
