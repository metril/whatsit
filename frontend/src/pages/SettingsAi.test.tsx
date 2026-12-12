import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { fakeBackend } from "../test/backend.ts";
import { isOff, renderApp, settle } from "../test/utils.tsx";

const section = async (name: string) => within(await screen.findByRole("region", { name }));

describe("Settings: AI service", () => {
  it("switching service drops the model, list and test result; switching back restores the saved model", async () => {
    const b = fakeBackend();
    b.settings.ai.model = "claude-a";
    b.settings.ai.openai_key = { set: true };
    b.testResult = { ok: true, message: "Connected.", models: ["claude-a", "claude-b"] };
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    expect(await ai.findByText("Connected.")).toBeInTheDocument();
    expect(ai.getByLabelText("Model").tagName).toBe("SELECT");
    await user.selectOptions(ai.getByLabelText("Service"), "openai");
    expect(ai.queryByText("Connected.")).not.toBeInTheDocument();
    const model = ai.getByLabelText("Model");
    expect(model.tagName).toBe("INPUT");
    expect(model).toHaveValue("");
    await user.selectOptions(ai.getByLabelText("Service"), "anthropic");
    expect(ai.getByLabelText("Model")).toHaveValue("claude-a");
  });

  it("a test result that arrives after the service changed is ignored", async () => {
    const b = fakeBackend();
    b.testResult = { ok: true, message: "Connected.", models: ["claude-a"] };
    const release = b.hold("POST /settings/test/anthropic");
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    await user.selectOptions(ai.getByLabelText("Service"), "gemini");
    release();
    await settle();
    expect(ai.queryByText("Connected.")).not.toBeInTheDocument();
    await user.selectOptions(ai.getByLabelText("Service"), "anthropic");
    expect(ai.queryByText("Connected.")).not.toBeInTheDocument();
  });

  it("an invalid monthly limit shows an error and blocks Save instead of removing the cap", async () => {
    const b = fakeBackend();
    b.settings.ai.monthly_limit_usd = 10;
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const limit = ai.getByLabelText("Monthly limit (USD)");
    expect(limit).toHaveValue("10");
    await user.clear(limit);
    await user.type(limit, "5-");
    expect(ai.getByRole("alert")).toHaveTextContent(/amount/i);
    expect(isOff(ai.getByRole("button", { name: "Save" }))).toBe(true);
    expect(b.count("PUT", "/settings")).toHaveLength(0);
    await user.clear(limit);
    await user.type(limit, "12.50");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ monthly_limit_usd: 12.5 }]));
  });

  it("only a truly empty limit removes the cap", async () => {
    const b = fakeBackend();
    b.settings.ai.monthly_limit_usd = 10;
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.clear(ai.getByLabelText("Monthly limit (USD)"));
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ monthly_limit_usd: null }]));
  });

  it("a pending Remove on a service that is no longer shown is not saved", async () => {
    const b = fakeBackend();
    b.settings.ai.openai_key = { set: true };
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.selectOptions(ai.getByLabelText("Service"), "openai");
    await user.click(ai.getByRole("button", { name: "Remove" }));
    await user.selectOptions(ai.getByLabelText("Service"), "anthropic");
    await user.selectOptions(ai.getByLabelText("Service"), "gemini");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ ai_provider: "gemini" }]));
  });

  it("warns that the OpenAI-compatible key is removed when its address changes", async () => {
    const b = fakeBackend();
    b.settings.ai.provider = "openai_compat";
    b.settings.ai.compat_url = "https://ai.example.com/v1";
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const field = ai.getByLabelText("Server address");
    await user.clear(field);
    await user.type(field, "https://ai2.example.com/v1");
    await user.click(ai.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Changing the OpenAI-compatible address removes its saved key.");
    expect(b.count("PUT", "/settings")).toHaveLength(0);
  });
});

describe("Settings: AI drafts, results and limits", () => {
  it("a key typed for a service that is switched away from survives saving the other one", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.selectOptions(ai.getByLabelText("Service"), "openai");
    await user.type(ai.getByLabelText("OpenAI key"), "sk-openai");
    await user.selectOptions(ai.getByLabelText("Service"), "gemini");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ ai_provider: "gemini" }]));
    await ai.findByText("Saved", { selector: "[role=status]" });
    await user.selectOptions(ai.getByLabelText("Service"), "openai");
    expect(ai.getByLabelText("OpenAI key")).toHaveValue("sk-openai");
  });

  it("replacing the key drops an earlier result and model list even though the key stays set", async () => {
    const b = fakeBackend();
    b.testResult = { ok: true, message: "Connected.", models: ["claude-a", "claude-b"] };
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    expect(await ai.findByText("Connected.")).toBeInTheDocument();
    expect(ai.getByLabelText("Model").tagName).toBe("SELECT");
    await user.click(ai.getByRole("button", { name: "Replace" }));
    await user.type(ai.getByLabelText("Anthropic key"), "sk-new");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await ai.findByText("Saved", { selector: "[role=status]" });
    expect(ai.queryByText("Connected.")).not.toBeInTheDocument();
    expect(ai.getByLabelText("Model").tagName).toBe("INPUT");
  });

  it("a test still running when the key is replaced is ignored", async () => {
    const b = fakeBackend();
    b.testResult = { ok: true, message: "Connected.", models: ["claude-a"] };
    const release = b.hold("POST /settings/test/anthropic");
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    await user.click(ai.getByRole("button", { name: "Replace" }));
    await user.type(ai.getByLabelText("Anthropic key"), "sk-new");
    await user.click(ai.getByRole("button", { name: "Save" }));
    await ai.findByText("Saved", { selector: "[role=status]" });
    release();
    await settle();
    expect(ai.queryByText("Connected.")).not.toBeInTheDocument();
    expect(ai.getByRole("button", { name: "Test" })).toBeInTheDocument();
  });

  it("a test error or busy state does not show under another service", async () => {
    const b = fakeBackend();
    b.testStatus = 500;
    const release = b.hold("POST /settings/test/anthropic");
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await user.click(ai.getByRole("button", { name: "Test" }));
    expect(ai.getByRole("button", { name: "Testing…" })).toBeInTheDocument();
    await user.selectOptions(ai.getByLabelText("Service"), "gemini");
    expect(ai.queryByRole("button", { name: "Testing…" })).not.toBeInTheDocument();
    release();
    await settle();
    expect(ai.queryByText("The test could not run.")).not.toBeInTheDocument();
  });

  it("accepts a decimal comma but never misreads a thousands separator", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const limit = ai.getByLabelText("Monthly limit (USD)");
    await user.type(limit, "1,250");
    expect(ai.getByRole("alert")).toHaveTextContent(/amount/i);
    await user.clear(limit);
    await user.type(limit, "12,50");
    expect(ai.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ monthly_limit_usd: 12.5 }]));
  });
});
