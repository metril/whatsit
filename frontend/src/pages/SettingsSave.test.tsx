import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { configuredSettings, fakeBackend } from "../test/backend.ts";
import { isOff, renderApp, settle } from "../test/utils.tsx";

const section = async (name: string) => within(await screen.findByRole("region", { name }));

describe("Settings: drafts and saving", () => {
  it("a trailing slash is not an unsaved change", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const servers = await section("Servers");
    const field = servers.getByLabelText("Homebox address");
    await user.type(field, "/");
    expect(isOff(servers.getByRole("button", { name: "Save" }))).toBe(true);
  });

  it("an address the server normalises shows Saved, lets Test run and gives no false warning", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    b.settings.labelmaker_key = { set: true };
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.type(lm.getByLabelText("Address"), "/");
    expect(isOff(lm.getByRole("button", { name: "Save" }))).toBe(true);
    await user.clear(lm.getByLabelText("Address"));
    await user.type(lm.getByLabelText("Address"), "https://labels2.example.com/");
    await user.click(lm.getByRole("button", { name: "Save" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change address" }));
    expect(await lm.findByText("Saved", { selector: "[role=status]" })).toBeInTheDocument();
    expect(lm.getByLabelText("Address")).toHaveValue("https://labels2.example.com");
    expect(lm.getByRole("button", { name: "Test" })).toBeEnabled();
    expect(isOff(lm.getByRole("button", { name: "Save" }))).toBe(true);
  });

  it("untouched fields follow newer saved settings instead of a stale copy", async () => {
    fakeBackend();
    const { client } = renderApp("/settings");
    const servers = await section("Servers");
    expect(await servers.findByLabelText("Homebox address")).toHaveValue("https://homebox.example.com");
    const next = configuredSettings();
    next.homebox_url = "https://newer.example.com";
    act(() => client.setQueryData(["settings"], next));
    await waitFor(() => expect(servers.getByLabelText("Homebox address")).toHaveValue("https://newer.example.com"));
  });

  it("keeps what was typed while a save is in flight", async () => {
    const b = fakeBackend();
    const release = b.hold("PUT /settings");
    renderApp("/settings");
    const user = userEvent.setup();
    const servers = await section("Servers");
    const hb = servers.getByLabelText("Homebox address");
    await user.clear(hb);
    await user.type(hb, "https://other.example.com");
    await user.click(servers.getByRole("button", { name: "Save" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change address" }));
    await user.clear(servers.getByLabelText("Paperless address"));
    await user.type(servers.getByLabelText("Paperless address"), "https://pl2.example.com");
    release();
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(1));
    await waitFor(() => expect(servers.getByLabelText("Homebox address")).toHaveValue("https://other.example.com"));
    expect(servers.getByLabelText("Paperless address")).toHaveValue("https://pl2.example.com");
    await waitFor(() => expect(isOff(servers.getByRole("button", { name: "Save" }))).toBe(false));
  });

  it("overlapping saves from two sections go one after the other", async () => {
    const b = fakeBackend();
    const release = b.hold("PUT /settings");
    renderApp("/settings");
    const user = userEvent.setup();
    const servers = await section("Servers");
    await user.type(servers.getByLabelText("Paperless address"), "x");
    await user.clear(servers.getByLabelText("Paperless address"));
    await user.type(servers.getByLabelText("Paperless address"), "https://pl3.example.com");
    await user.click(servers.getByRole("button", { name: "Save" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change address" }));
    const lm = await section("Label maker");
    await user.type(lm.getByLabelText("Address"), "https://labels.example.com");
    await user.click(lm.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(1));
    await settle();
    expect(b.count("PUT", "/settings")).toHaveLength(1); // the second waits for the first
    release();
    await waitFor(() => expect(b.count("PUT", "/settings")).toHaveLength(2));
    await lm.findByText("Saved", { selector: "[role=status]" });
    await servers.findByText("Saved", { selector: "[role=status]" });
  });
});

describe("Settings: label maker result", () => {
  it("is dropped when the address or key changes and ignored if it arrives late", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    b.settings.labelmaker_key = { set: true };
    b.testResult = { ok: true, message: "Label maker answered." };
    const release = b.hold("POST /settings/test/labelmaker");
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.click(lm.getByRole("button", { name: "Test" }));
    await user.type(lm.getByLabelText("Address"), "2");
    release();
    await settle();
    expect(lm.queryByText("Label maker answered.")).not.toBeInTheDocument();
  });

  it("is dropped after a save that changes the key, though the key stays set", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    b.settings.labelmaker_key = { set: true };
    b.testResult = { ok: true, message: "Label maker answered." };
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.click(lm.getByRole("button", { name: "Test" }));
    expect(await lm.findByText("Label maker answered.")).toBeInTheDocument();
    await user.click(lm.getByRole("button", { name: "Replace" }));
    await user.type(lm.getByLabelText("Key"), "new-key");
    await user.click(lm.getByRole("button", { name: "Save" }));
    await lm.findByText("Saved", { selector: "[role=status]" });
    expect(lm.queryByText("Label maker answered.")).not.toBeInTheDocument();
  });

  it("says why Test is off while there are unsaved changes", async () => {
    const b = fakeBackend();
    b.settings.labelmaker_url = "https://labels.example.com";
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.type(lm.getByLabelText("Address"), "2");
    expect(lm.getByRole("button", { name: "Test" })).toBeDisabled();
    expect(lm.getByText("Save your changes to test them.")).toBeVisible();
  });
});

describe("Settings: secret focus", () => {
  it("Replace moves focus to the new field, Remove to Undo, Undo back to Replace", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Replace" }));
    expect(ai.getByLabelText("Anthropic key")).toHaveFocus();
    await user.click(ai.getByRole("button", { name: "Keep the saved one" }));
    expect(ai.getByRole("button", { name: "Replace" })).toHaveFocus();
    await user.click(ai.getByRole("button", { name: "Remove" }));
    expect(ai.getByRole("button", { name: "Undo" })).toHaveFocus();
    await user.click(ai.getByRole("button", { name: "Undo" }));
    expect(ai.getByRole("button", { name: "Replace" })).toHaveFocus();
  });
});

describe("Settings: focus and stale reads", () => {
  it("a focused Save keeps focus after saving", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    await user.type(lm.getByLabelText("Address"), "https://labels.example.com");
    const save = lm.getByRole("button", { name: "Save" });
    await user.click(save);
    await lm.findByText("Saved", { selector: "[role=status]" });
    expect(isOff(save)).toBe(true);
    expect(save).toHaveFocus();
  });

  it("an older settings read that finishes after a save cannot undo it", async () => {
    const b = fakeBackend();
    const { client } = renderApp("/settings");
    const user = userEvent.setup();
    const lm = await section("Label maker");
    const release = b.hold("GET /settings"); // holds the next read, not the first
    act(() => void client.refetchQueries({ queryKey: ["settings"] })); // read starts, answer held
    await user.type(lm.getByLabelText("Address"), "https://labels.example.com");
    await user.click(lm.getByRole("button", { name: "Save" }));
    await lm.findByText("Saved", { selector: "[role=status]" });
    release();
    await settle();
    expect(lm.getByLabelText("Address")).toHaveValue("https://labels.example.com");
  });
});
