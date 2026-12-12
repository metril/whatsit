import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "../test/utils.tsx";
import { fakeBackend } from "../test/backend.ts";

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
    expect(localStorage.length + sessionStorage.length).toBe(0);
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
    b.connections.homebox = { server_configured: true, connected: true, account: "ada" };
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
    expect(within(panel("Paperless")).getByText(/hasn't set the Paperless address/)).toBeInTheDocument();
  });
});
