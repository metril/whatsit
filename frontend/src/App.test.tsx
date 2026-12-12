import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { renderApp, where } from "./test/utils.tsx";
import { fakeBackend } from "./test/backend.ts";
import { server } from "./test/server.ts";

describe("app states", () => {
  it("shows setup, sign-in or home according to state", async () => {
    fakeBackend({ me: { state: "setup", user: null } });
    const { unmount } = renderApp();
    expect(await screen.findByLabelText("Setup code")).toBeInTheDocument();
    unmount();

    fakeBackend({ me: { state: "signed_out", user: null } });
    const second = renderApp();
    expect(await screen.findByRole("link", { name: "Sign in" })).toBeInTheDocument();
    second.unmount();

    fakeBackend();
    renderApp();
    expect(await screen.findByRole("heading", { name: /Hello, Ada Admin/ })).toBeInTheDocument();
  });

  it("wrong setup code shows the server message and keeps the input", async () => {
    fakeBackend({ me: { state: "setup", user: null } });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Setup code"), "nope");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("That setup code is not correct")).toBeInTheDocument();
    expect(screen.getByLabelText("Setup code")).toHaveValue("nope");
  });

  it("the right setup code signs in", async () => {
    fakeBackend({ me: { state: "setup", user: null } });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Setup code"), "123456");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("heading", { name: /Hello/ })).toBeInTheDocument();
  });

  it("401 returns to sign-in with next", async () => {
    const b = fakeBackend();
    b.connectionsStatus = 401;
    renderApp("/connections");
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link).toHaveAttribute("href", "/api/v1/auth/login?next=%2Fconnections");
  });

  it("offers Retry when the server can't be reached", async () => {
    server.use(http.get("/api/v1/auth/me", () => HttpResponse.error()));
    renderApp();
    expect(await screen.findByText(/can't be reached/)).toBeInTheDocument();
    fakeBackend();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: /Hello/ })).toBeInTheDocument();
  });
});

describe("sign-in errors", () => {
  const cases: [string, string][] = [
    ["denied", "Sign-in was cancelled or refused."],
    ["unavailable", "The sign-in service can't be reached. Try again in a moment."],
    ["expired", "That sign-in took too long. Try again."],
    ["config_changed", "Sign-in settings just changed. Try again."],
    ["failed", "Sign-in didn't work. Try again, or ask your admin."],
    ["<b>weird</b>", "Sign-in didn't work. Try again, or ask your admin."],
  ];
  it.each(cases)("%s shows its message and leaves the address bar clean", async (code, text) => {
    fakeBackend({ me: { state: "signed_out", user: null } });
    renderApp(`/?sign_in_error=${encodeURIComponent(code)}`);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByText(/weird/)).not.toBeInTheDocument();
    await waitFor(() => expect(where().search).toBe(""));
  });
});
