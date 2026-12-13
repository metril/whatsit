import { describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp, where } from "../test/utils.tsx";
import { configuredSettings, emptySettings, fakeBackend } from "../test/backend.ts";
import { nav } from "../lib/nav.ts";
import { http, HttpResponse } from "msw";
import { server } from "../test/server.ts";

const section = async (name: string) => within(await screen.findByRole("region", { name }));

describe("Settings: secrets", () => {
  it("saved secret is never rendered", async () => {
    fakeBackend();
    renderApp("/settings");
    const ai = await section("AI");
    expect(ai.getByText("Saved")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "AI" }).querySelector("input[type=password]")).toBeNull();
    expect(ai.getByRole("button", { name: "Replace" })).toBeInTheDocument();
    expect(ai.getByRole("button", { name: "Remove" })).toBeInTheDocument();
  });

  it("replacing a secret sends only that field and clears the input", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Replace" }));
    const input = ai.getByLabelText("Anthropic key");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "off");
    await user.type(input, "sk-new");
    await user.click(ai.getByRole("button", { name: "Save" }));
    expect(await ai.findByText("Saved", { selector: "[role=status]" })).toBeInTheDocument();
    expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ anthropic_key: "sk-new" }]);
    expect(screen.queryByDisplayValue("sk-new")).not.toBeInTheDocument();
    expect(JSON.stringify({ ...localStorage })).not.toContain("sk-new"); // only who is signed in is kept
  });

  it("remove sends null", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Remove" }));
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ anthropic_key: null }]));
  });

  it("test fills the model list", async () => {
    const b = fakeBackend();
    b.testResult = { ok: true, message: "Connected.", models: ["claude-a", "claude-b"] };
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    expect(await ai.findByText("Connected.")).toBeInTheDocument();
    const select = ai.getByLabelText("Model");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(
      expect.arrayContaining(["claude-a", "claude-b"]),
    );
    await user.selectOptions(select, "claude-b");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ ai_model: "claude-b" }]));
    expect(b.count("POST", "/settings/test/anthropic")).toHaveLength(1);
  });

  it("a failed save shows the message and keeps what was typed", async () => {
    const b = fakeBackend();
    b.saveError = { status: 422, code: "validation_error", message: "labelmaker_url: must be an http(s) URL" };
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.type(lm.getByLabelText("Address"), "nonsense");
    await user.click(lm.getByRole("button", { name: "Save" }));
    expect(await lm.findByText("labelmaker_url: must be an http(s) URL")).toBeInTheDocument();
    expect(lm.getByLabelText("Address")).toHaveValue("nonsense");
  });
});

describe("Settings: address warnings", () => {
  it("warns before changing a set Homebox address, in the agreed words", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const servers = await section("Servers");
    const field = servers.getByLabelText("Homebox address");
    await user.clear(field);
    await user.type(field, "https://other.example.com");
    await user.click(servers.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Changing the Homebox address disconnects everyone from Homebox.");
    expect(b.count("PUT", "/settings")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Change address" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ homebox_url: "https://other.example.com" }]));
  });

  it("does not warn when the address was empty", async () => {
    const b = fakeBackend();
    b.settings = configuredSettings();
    b.settings.paperless_url = null;
    renderApp("/settings");
    const user = userEvent.setup();
    const servers = await section("Servers");
    await user.type(servers.getByLabelText("Paperless address"), "https://p.example.com");
    await user.click(servers.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("warns that the label maker key is removed when its address changes", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    b.settings.labelmaker_key = { set: true };
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    const field = lm.getByLabelText("Address");
    await user.clear(field);
    await user.type(field, "https://labels2.example.com");
    await user.click(lm.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Changing the label maker address removes its saved key.");
  });
});

describe("Settings: sign-in", () => {
  it("asks for the public address first, pre-filled with this origin", async () => {
    const b = fakeBackend();
    b.settings = emptySettings();
    renderApp("/settings");
    const user = userEvent.setup();
    const signIn = await section("Sign-in");
    const field = signIn.getByLabelText("Public address");
    expect(field).toHaveValue(window.location.origin);
    expect(signIn.queryByText(/api\/v1\/auth\/callback/)).not.toBeInTheDocument();
    await user.click(signIn.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ public_url: window.location.origin }]));
    expect(await signIn.findByDisplayValue(`${window.location.origin}/api/v1/auth/callback`)).toBeInTheDocument();
  });

  it("shows the redirect address and Copy selects it without the clipboard API", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    const signIn = await section("Sign-in");
    const url = "https://whatsit.example.com/api/v1/auth/callback";
    const box = signIn.getByLabelText("Redirect address") as HTMLTextAreaElement;
    expect(box).toHaveValue(url);
    await user.click(signIn.getByRole("button", { name: "Copy" }));
    expect(box.selectionStart).toBe(0);
    expect(box.selectionEnd).toBe(url.length);
    expect(await signIn.findByText("Selected. Copy it with your keyboard.")).toBeInTheDocument();
  });

  it("explains the test, then navigates the whole page to authorize_url", async () => {
    const b = fakeBackend();
    const go = vi.spyOn(nav, "to").mockImplementation(() => {});
    renderApp("/settings");
    const user = userEvent.setup();
    const signIn = await section("Sign-in");
    await user.click(signIn.getByRole("button", { name: "Test sign-in" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("You'll sign in once to prove it works.");
    expect(dialog).toHaveTextContent("Nothing changes if it fails.");
    expect(b.count("POST", "/auth/oidc-test")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://id.example.com/authorize?x=1"));
    expect(b.count("POST", "/auth/oidc-test")[0].body).toEqual({
      issuer: "https://id.example.com",
      client_id: "whatsit",
      admin_group: "admins",
    });
    go.mockRestore();
  });

  it("oidc_test=error shows the message as plain text and cleans the address", async () => {
    fakeBackend();
    renderApp("/settings?oidc_test=error&message=%3Cb%3EThe%20groups%20claim%20is%20missing%3C%2Fb%3E");
    expect(await screen.findByText("<b>The groups claim is missing</b>")).toBeInTheDocument();
    await waitFor(() => expect(where().search).toBe(""));
  });

  it("oidc_test=ok says it worked", async () => {
    fakeBackend();
    renderApp("/settings?oidc_test=ok");
    expect(await screen.findByText(/Sign-in test passed/)).toBeInTheDocument();
    await waitFor(() => expect(where().search).toBe(""));
  });
});

describe("Settings: footer", () => {
  it("shows the app version", async () => {
    fakeBackend();
    renderApp("/settings");
    expect(await screen.findByText(/1\.2\.3/)).toBeInTheDocument();
  });
});

describe("Settings: photos", () => {
  it("keep days saves and shows its range", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const photos = await section("Photos");
    const input = photos.getByLabelText(/Keep photos for/);
    expect(input).toHaveValue("30");
    expect(photos.getByText(/days after saving \(1 to 365\)\. Homebox keeps its own copies/)).toBeInTheDocument();
    await user.clear(input);
    await user.type(input, "400");
    expect(photos.getByText("Enter a whole number of days from 1 to 365.")).toBeInTheDocument();
    expect(photos.getByRole("button", { name: "Save" })).toHaveAttribute("aria-disabled", "true");
    await user.clear(input);
    await user.type(input, "7");
    await user.click(photos.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ photo_keep_days: 7 }]));
  });
});

describe("Settings: label tape", () => {
  it("admin picks the tape from the label maker list", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    b.settings.labelmaker_key = { set: true };
    server.use(http.get("/api/v1/labelmaker/tapes", () => HttpResponse.json([{ width_mm: 12, family: "tze" }, { width_mm: 24, family: "tze" }, { width_mm: 9, family: "hse_2_1" }])));
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    const pick = await lm.findByRole("combobox", { name: "Tape" });
    expect(pick).toHaveValue("12|tze");
    await user.selectOptions(pick, "24 mm TZe");
    await user.click(lm.getByRole("button", { name: "Save tape" }));
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(1));
    expect(b.count("PUT", "/settings")[0].body).toEqual({ label_tape: { width_mm: 24, family: "tze" } });
  });
});
