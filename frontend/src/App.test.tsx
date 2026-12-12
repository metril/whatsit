import { describe, expect, it } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { renderApp, settle, where } from "./test/utils.tsx";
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

describe("sign out", () => {
  it("leads back to sign-in", async () => {
    fakeBackend();
    renderApp();
    await userEvent.click((await screen.findAllByRole("button", { name: "Sign out" }))[0]);
    expect(await screen.findByRole("link", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Hello/ })).not.toBeInTheDocument();
  });

  it("leads to setup when sign-in isn't set up yet", async () => {
    const b = fakeBackend();
    b.afterLogout = { state: "setup", user: null };
    renderApp();
    await userEvent.click((await screen.findAllByRole("button", { name: "Sign out" }))[0]);
    expect(await screen.findByLabelText("Setup code")).toBeInTheDocument();
  });

  it("if the state can't be read after sign-out, offers Retry instead of the signed-in screen", async () => {
    fakeBackend();
    renderApp();
    const button = (await screen.findAllByRole("button", { name: "Sign out" }))[0];
    server.use(http.get("/api/v1/auth/me", () => HttpResponse.error()));
    await userEvent.click(button);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Hello/ })).not.toBeInTheDocument();
  });

  it("a failed sign-out says so and stays signed in", async () => {
    const b = fakeBackend();
    b.logoutStatus = 500;
    renderApp();
    await userEvent.click((await screen.findAllByRole("button", { name: "Sign out" }))[0]);
    expect(await screen.findByText("Sign-out failed on the server.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Hello/ })).toBeInTheDocument();
  });
});

describe("responses", () => {
  it("a 200 that is not JSON shows a plain message with Retry", async () => {
    server.use(http.get("/api/v1/auth/me", () => new HttpResponse("<html>proxy</html>", { status: 200 })));
    renderApp();
    expect(await screen.findByText("The server sent something unexpected. Try again.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("sign-in return path", () => {
  it("drops sign_in_error without leaving a stray separator", async () => {
    fakeBackend({ me: { state: "signed_out", user: null } });
    renderApp("/?sign_in_error=denied&foo=1");
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link).toHaveAttribute("href", "/api/v1/auth/login?next=%2F%3Ffoo%3D1");
  });

  it("keeps other parameters of the current path", async () => {
    fakeBackend({ me: { state: "signed_out", user: null } });
    renderApp("/connections?x=1&sign_in_error=failed");
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link).toHaveAttribute("href", "/api/v1/auth/login?next=%2Fconnections%3Fx%3D1");
  });
});

describe("a 401 from the state read itself", () => {
  const unauthorised = (calls: { n: number }) =>
    http.get("/api/v1/auth/me", () => {
      calls.n += 1;
      return HttpResponse.json({ error: { code: "auth_required", message: "Sign in required" } }, { status: 401 });
    });

  it("on first load makes one call and shows Retry, with no loop", async () => {
    const calls = { n: 0 };
    server.use(unauthorised(calls));
    renderApp();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    await settle();
    expect(calls.n).toBe(1);
  });

  it("after sign-out makes one more call and shows Retry, with no loop", async () => {
    fakeBackend();
    renderApp();
    const button = (await screen.findAllByRole("button", { name: "Sign out" }))[0];
    const calls = { n: 0 };
    server.use(unauthorised(calls));
    await userEvent.click(button);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    await settle();
    expect(calls.n).toBe(1);
  });

  it("on a refetch after data has loaded makes one call and does not loop", async () => {
    fakeBackend();
    const { client } = renderApp();
    await screen.findByRole("heading", { name: /Hello/ });
    const calls = { n: 0 };
    server.use(unauthorised(calls));
    await act(async () => { await client.refetchQueries({ queryKey: ["me"] }); });
    await settle();
    expect(calls.n).toBe(1);
  });
});
