import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { fakeBackend } from "../test/backend.ts";
import { server } from "../test/server.ts";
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

  it("batch AI for new shoots is saved from the AI section", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const box = ai.getByRole("checkbox", { name: "Batch AI for new shoots" });
    expect(box).not.toBeChecked();
    await user.click(box);
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.settings.ai.ai_mode).toBe("batch"));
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

describe("Settings: AI use, prices and what is sent", () => {
  it("shows use by person against the limit", async () => {
    const b = fakeBackend();
    b.settings.ai.monthly_limit_usd = 5;
    b.usage = {
      month: "2026-12",
      limit_usd: 5,
      spent_usd: 1.25,
      reserved_usd: 0.5,
      unpriced_calls: 2,
      people: [
        { name: "Sam Member", calls: 7, usd: 0.75 },
        { name: "Ada Admin", calls: 3, usd: 0.5 },
      ],
    };
    renderApp("/settings");
    const ai = await section("AI");
    const meter = await ai.findByRole("meter", { name: "Used this month" });
    expect(meter).toHaveAttribute("aria-valuenow", "1.75");
    expect(meter).toHaveAttribute("aria-valuemax", "5");
    expect(ai.getByText("$1.75 of $5.00 this month")).toBeInTheDocument();
    expect(ai.getByText(/\$0\.50 is held for photos being read/)).toBeInTheDocument();
    expect(ai.getByText(/2 calls had no price/)).toBeInTheDocument();
    const rows = ai.getAllByRole("row").filter((r) => within(r).queryByText(/Sam Member|Ada Admin/));
    expect(rows[0]).toHaveTextContent("Sam Member7$0.75");
    expect(rows[1]).toHaveTextContent("Ada Admin3$0.50");
  });

  it("says so when there is no limit", async () => {
    fakeBackend();
    renderApp("/settings");
    const ai = await section("AI");
    expect(await ai.findByText(/No monthly limit is set/)).toBeInTheDocument();
    expect(ai.queryByRole("meter")).not.toBeInTheDocument();
  });

  it("warns about free Gemini keys, and only for Gemini", async () => {
    fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const warning = "With a free Gemini key, Google may use your photos to improve its products. Use a paid key to prevent that.";
    expect(ai.queryByText(warning)).not.toBeInTheDocument();
    await user.selectOptions(ai.getByLabelText("Service"), "gemini");
    expect(ai.getByText(warning)).toBeInTheDocument();
    await user.selectOptions(ai.getByLabelText("Service"), "openai");
    expect(ai.queryByText(warning)).not.toBeInTheDocument();
  });

  it("saves the Homebox tags choice", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const box = ai.getByRole("checkbox", { name: "Use my Homebox tags" });
    expect(box).toBeChecked();
    expect(ai.getByText("Tag names from the collection go to the AI service with each photo.")).toBeInTheDocument();
    await user.click(box);
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ ai_send_tags: false }]));
  });

  it("saves the barcode lookup choice", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const box = ai.getByRole("checkbox", { name: "Look up barcodes through Homebox. The number is sent to public product databases." });
    expect(box).toBeChecked();
    await user.click(box);
    await user.click(ai.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(b.count("PUT", "/settings").map((c) => c.body)).toEqual([{ barcode_lookup: false }]));
  });

  it("lists prices with the date they were checked, and saves an edited price", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    expect(await ai.findByText("Checked 12 December 2026. Change a price if your provider's differs.")).toBeInTheDocument();
    const input = ai.getByLabelText("Input price for claude-opus-5-5");
    expect(input).toHaveValue("4");
    expect(isOff(ai.getByRole("button", { name: "Save price for claude-opus-5-5" }))).toBe(true);
    await user.clear(input);
    await user.type(input, "4.5");
    await user.click(ai.getByRole("button", { name: "Save price for claude-opus-5-5" }));
    await waitFor(() =>
      expect(b.count("PUT", "/settings/prices").map((c) => c.body)).toEqual([
        { provider: "anthropic", model: "claude-opus-5-5", input_usd: 4.5, output_usd: 20 },
      ]),
    );
    expect(await ai.findByText("Edited")).toBeInTheDocument();
  });

  it("refuses a price outside 0 to 10000 and puts a default back with Reset", async () => {
    const b = fakeBackend();
    b.prices.prices[0] = { ...b.prices.prices[0], input_usd: 9, edited: true };
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    const input = await ai.findByLabelText("Output price for claude-haiku-4-5");
    await user.clear(input);
    await user.type(input, "10001");
    expect(ai.getByRole("alert")).toHaveTextContent(/0 to 10000/);
    expect(isOff(ai.getByRole("button", { name: "Save price for claude-haiku-4-5" }))).toBe(true);
    await user.click(ai.getByRole("button", { name: "Reset price for claude-opus-5-5" }));
    await waitFor(() =>
      expect(b.count("PUT", "/settings/prices").map((c) => c.body)).toEqual([
        { provider: "anthropic", model: "claude-opus-5-5", input_usd: null, output_usd: null },
      ]),
    );
    await waitFor(() => expect(ai.queryByText("Edited")).not.toBeInTheDocument());
    expect(ai.getByLabelText("Input price for claude-opus-5-5")).toHaveValue("4");
  });

  it("adds a price for a model that is not listed", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await ai.findByText(/Checked 12 December 2026/);
    await user.selectOptions(ai.getByLabelText("Service for new price"), "openai_compat");
    await user.type(ai.getByLabelText("Model for new price"), "my-model");
    await user.type(ai.getByLabelText("Input price for new model"), "1");
    await user.type(ai.getByLabelText("Output price for new model"), "2.5");
    await user.click(ai.getByRole("button", { name: "Add price" }));
    await waitFor(() =>
      expect(b.count("PUT", "/settings/prices").map((c) => c.body)).toEqual([
        { provider: "openai_compat", model: "my-model", input_usd: 1, output_usd: 2.5 },
      ]),
    );
    expect(await ai.findByLabelText("Input price for my-model")).toHaveValue("1");
  });

  it("keeps what was typed for a new price when the save is refused", async () => {
    const b = fakeBackend();
    server.use(http.put("/api/v1/settings/prices", () => HttpResponse.json({ error: { code: "server_error", message: "Not saved." } }, { status: 500 })));
    renderApp("/settings");
    const user = userEvent.setup();
    const ai = await section("AI");
    await ai.findByText(/Checked 12 December 2026/);
    await user.type(ai.getByLabelText("Model for new price"), "my-model");
    await user.type(ai.getByLabelText("Input price for new model"), "1");
    await user.type(ai.getByLabelText("Output price for new model"), "2");
    await user.click(ai.getByRole("button", { name: "Add price" }));
    expect(await ai.findByText("Not saved.")).toBeInTheDocument();
    expect(ai.getByLabelText("Model for new price")).toHaveValue("my-model");
    expect(ai.getByLabelText("Input price for new model")).toHaveValue("1");
    expect(b.prices.prices.some((p) => p.model === "my-model")).toBe(false);
  });

  it("lists two people with the same name", async () => {
    const b = fakeBackend();
    b.usage = { ...b.usage, people: [{ name: "Sam", calls: 1, usd: 0.1 }, { name: "Sam", calls: 2, usd: 0.2 }] };
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    renderApp("/settings");
    const ai = await section("AI");
    expect(await ai.findAllByText("Sam")).toHaveLength(2);
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it("lists what is sent", async () => {
    const b = fakeBackend();
    renderApp("/settings");
    const ai = await section("AI");
    const list = await ai.findByRole("list", { name: "What is sent" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(b.aiStatus.sends);
  });
});
