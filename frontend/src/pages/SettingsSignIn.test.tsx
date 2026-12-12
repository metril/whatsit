import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { nav } from "../lib/nav.ts";
import { fakeBackend } from "../test/backend.ts";
import { isOff, renderApp, settle } from "../test/utils.tsx";

const section = async (name: string) => within(await screen.findByRole("region", { name }));

async function fillAndAsk() {
  const user = userEvent.setup();
  const si = await section("Sign-in");
  await user.click(si.getByRole("button", { name: "Test sign-in" }));
  return { user, si, dialog: await screen.findByRole("dialog") };
}

describe("Settings: OIDC test dialog", () => {
  it("keeps focus on Continue while the request runs, and Escape cancels without navigating", async () => {
    const b = fakeBackend();
    const release = b.hold("POST /auth/oidc-test");
    const go = vi.spyOn(nav, "to").mockImplementation(() => {});
    renderApp("/settings");
    const { user, dialog } = await fillAndAsk();
    const cont = within(dialog).getByRole("button", { name: "Continue" });
    await user.click(cont);
    await waitFor(() => expect(b.count("POST", "/auth/oidc-test")).toHaveLength(1));
    expect(cont).toHaveFocus();
    expect(cont).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    release();
    await settle();
    expect(go).not.toHaveBeenCalled();
    go.mockRestore();
  });

  it("Cancel during the request does not navigate", async () => {
    const b = fakeBackend();
    const release = b.hold("POST /auth/oidc-test");
    const go = vi.spyOn(nav, "to").mockImplementation(() => {});
    renderApp("/settings");
    const { user, dialog } = await fillAndAsk();
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    release();
    await settle();
    expect(go).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
    go.mockRestore();
  });

  it("Escape still works when focus has fallen to the page body, and Tab pulls it back in", async () => {
    fakeBackend();
    renderApp("/settings");
    const { user, dialog } = await fillAndAsk();
    (document.activeElement as HTMLElement).blur();
    expect(document.body).toHaveFocus();
    await user.tab();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("Settings: OIDC client secret", () => {
  it("offers no Remove for the saved client secret", async () => {
    fakeBackend();
    renderApp("/settings");
    const si = await section("Sign-in");
    expect(await si.findByText("Saved")).toBeInTheDocument();
    expect(si.getByRole("button", { name: "Replace" })).toBeInTheDocument();
    expect(si.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
  });

  it("asks for the secret again when the issuer or client ID changed", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const si = await section("Sign-in");
    expect(await si.findByRole("button", { name: "Test sign-in" })).toBeEnabled();
    await user.type(si.getByLabelText("Client ID"), "2");
    expect(si.getByRole("button", { name: "Test sign-in" })).toBeDisabled();
    expect(si.getByLabelText("Client secret")).toHaveAttribute("type", "password");
    expect(si.getByText(/issuer or client ID changed/)).toBeInTheDocument();
    await user.type(si.getByLabelText("Client secret"), "new");
    expect(si.getByRole("button", { name: "Test sign-in" })).toBeEnabled();
  });
});

describe("Settings: values survive a failed OIDC test", () => {
  it("keeps non-secret values across the round trip and never the secret", async () => {
    fakeBackend();
    const go = vi.spyOn(nav, "to").mockImplementation(() => {});
    const first = renderApp("/settings");
    const user = userEvent.setup();
    const si = await section("Sign-in");
    const issuer = si.getByLabelText("Issuer address");
    await user.clear(issuer);
    await user.type(issuer, "https://other-id.example.com");
    await user.clear(si.getByLabelText("Client ID"));
    await user.type(si.getByLabelText("Client ID"), "client-2");
    await user.type(si.getByLabelText("Client secret"), "super-secret-value");
    await user.clear(si.getByLabelText("Admin group"));
    await user.type(si.getByLabelText("Admin group"), "staff");
    await user.click(si.getByRole("button", { name: "Test sign-in" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenCalled());
    const stored = JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage });
    expect(stored).toContain("other-id.example.com");
    expect(stored).not.toContain("super-secret-value");
    first.unmount();

    fakeBackend();
    renderApp("/settings?oidc_test=error&message=The%20test%20failed");
    const again = await section("Sign-in");
    await waitFor(() => expect(again.getByLabelText("Issuer address")).toHaveValue("https://other-id.example.com"));
    expect(again.getByLabelText("Client ID")).toHaveValue("client-2");
    expect(again.getByLabelText("Admin group")).toHaveValue("staff");
    expect(again.getByLabelText("Client secret")).toHaveValue("");
    expect(again.getByText(/Enter the client secret again/)).toBeInTheDocument();
    await waitFor(() => expect(sessionStorage.length).toBe(0));
    go.mockRestore();
  });

  it("forgets them after a passed test", async () => {
    fakeBackend();
    sessionStorage.setItem("whatsit.oidc-test", JSON.stringify({ issuer: "https://x.example.com", clientId: "c", group: "g" }));
    renderApp("/settings?oidc_test=ok");
    const si = await section("Sign-in");
    expect(si.getByLabelText("Issuer address")).toHaveValue("https://id.example.com");
    await waitFor(() => expect(sessionStorage.length).toBe(0));
  });
});

describe("Settings: OIDC attempts and hints", () => {
  it("a late failure after Cancel shows nothing and does not clear a second attempt's busy state", async () => {
    const b = fakeBackend();
    b.oidcError = { status: 502, code: "oidc_unavailable", message: "Provider unreachable." };
    const first = b.hold("POST /auth/oidc-test");
    const second = b.hold("POST /auth/oidc-test");
    renderApp("/settings");
    const { user, si, dialog } = await fillAndAsk();
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await user.click(si.getByRole("button", { name: "Test sign-in" }));
    const again = within(await screen.findByRole("dialog")).getByRole("button", { name: "Continue" });
    await user.click(again);
    expect(isOff(again)).toBe(true);
    first();
    await settle();
    expect(screen.queryByText("Provider unreachable.")).not.toBeInTheDocument();
    expect(isOff(again)).toBe(true);
    second();
    expect(await si.findByText("Provider unreachable.")).toBeInTheDocument();
  });

  it("asks for the secret again only if one was typed, or the saved one can't be used", async () => {
    fakeBackend();
    const go = vi.spyOn(nav, "to").mockImplementation(() => {});
    const first = renderApp("/settings");
    const user = userEvent.setup();
    const si = await section("Sign-in");
    await user.clear(si.getByLabelText("Admin group"));
    await user.type(si.getByLabelText("Admin group"), "staff");
    await user.click(si.getByRole("button", { name: "Test sign-in" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenCalled());
    first.unmount();
    fakeBackend();
    renderApp("/settings?oidc_test=error&message=failed");
    const again = await section("Sign-in");
    await waitFor(() => expect(again.getByLabelText("Admin group")).toHaveValue("staff"));
    expect(again.queryByText(/Enter the client secret again/)).not.toBeInTheDocument();
    expect(again.getByRole("button", { name: "Test sign-in" })).toBeEnabled();
    go.mockRestore();
  });
});

describe("Settings: opened at another address", () => {
  it("with sign-in active, says to sign in there", async () => {
    fakeBackend();
    const origin = vi.spyOn(nav, "origin").mockReturnValue("http://localhost:8000");
    renderApp("/settings");
    const si = await section("Sign-in");
    expect(si.getByText("Open whatsit at https://whatsit.example.com and sign in there.")).toBeInTheDocument();
    expect(si.queryByText(/restart it for a new setup code/)).not.toBeInTheDocument();
    origin.mockRestore();
  });

  it("turns Test sign-in off and says where to continue", async () => {
    const b = fakeBackend();
    b.settings.oidc.active = false;
    const origin = vi.spyOn(nav, "origin").mockReturnValue("http://localhost:8000");
    renderApp("/settings");
    const si = await section("Sign-in");
    expect(si.getByRole("button", { name: "Test sign-in" })).toBeDisabled();
    expect(si.getByText("Open whatsit at https://whatsit.example.com, restart it for a new setup code, and continue there.")).toBeInTheDocument();
    origin.mockRestore();
  });

  it("does not open the test dialog from there", async () => {
    fakeBackend();
    const origin = vi.spyOn(nav, "origin").mockReturnValue("http://localhost:8000");
    renderApp("/settings");
    const si = await section("Sign-in");
    await userEvent.setup().click(si.getByRole("button", { name: "Test sign-in" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    origin.mockRestore();
  });

  it("is quiet and enabled at the public address", async () => {
    fakeBackend();
    renderApp("/settings");
    const si = await section("Sign-in");
    expect(si.getByRole("button", { name: "Test sign-in" })).toBeEnabled();
    expect(si.queryByText(/restart it for a new setup code/)).not.toBeInTheDocument();
  });
});

describe("Settings: changing the public address", () => {
  it("asks first while sign-in is active, naming the provider's redirect address", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const si = await section("Sign-in");
    const field = si.getByLabelText("Public address");
    await user.clear(field);
    await user.type(field, "https://other.example.com");
    await user.click(si.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(/redirect address/i);
    expect(dialog).toHaveTextContent(/provider/i);
    expect(b.count("PUT", "/settings")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(b.count("PUT", "/settings")).toHaveLength(0);
    await user.click(si.getByRole("button", { name: "Save" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change address" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ public_url: "https://other.example.com" }]));
  });

  it("saves straight away while sign-in is not active yet", async () => {
    const b = fakeBackend();
    b.settings.oidc.active = false;
    renderApp("/settings");
    const user = userEvent.setup();
    const si = await section("Sign-in");
    const field = si.getByLabelText("Public address");
    await user.clear(field);
    await user.type(field, "https://other.example.com");
    await user.click(si.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
