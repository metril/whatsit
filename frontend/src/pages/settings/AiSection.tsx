import { useState } from "react";
import { api } from "../../api/client.ts";
import type { Provider, Settings, SettingsIn } from "../../api/types.ts";
import { Field, SelectField } from "../../components/Field.tsx";
import { Notice } from "../../components/Notice.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { SecretField } from "../../components/SecretField.tsx";
import { useDrafts } from "../../lib/drafts.ts";
import { only, parseLimit, secretChange, textChange } from "../../lib/diff.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { Model } from "./Model.tsx";
import { PriceTable } from "./PriceTable.tsx";
import { UsagePanel } from "./UsagePanel.tsx";
import { WhatsSent } from "../../components/WhatsSent.tsx";
import { useTester } from "./useTester.tsx";
import { addressWarnings, useSaveSettings } from "./save.ts";

const PROVIDERS: [Provider, string][] = [
  ["anthropic", "Anthropic"],
  ["openai", "OpenAI"],
  ["gemini", "Gemini"],
  ["ollama", "Ollama"],
  ["openai_compat", "OpenAI-compatible server"],
];

/** Which draft feeds which settings field. */
const DRAFT_OF: Partial<Record<keyof SettingsIn, keyof Drafts>> = {
  ai_provider: "provider",
  ai_model: "model",
  monthly_limit_usd: "limit",
  ai_send_tags: "send_tags",
  ai_mode: "batch",
  barcode_lookup: "barcode_lookup",
  anthropic_key: "anthropic_key",
  openai_key: "openai_key",
  gemini_key: "gemini_key",
  compat_key: "compat_key",
  ollama_url: "ollama_url",
  compat_url: "compat_url",
};

interface Drafts {
  provider: Provider | "";
  model: string;
  limit: string;
  send_tags: boolean;
  batch: boolean;
  barcode_lookup: boolean;
  anthropic_key: SecretDraft;
  openai_key: SecretDraft;
  gemini_key: SecretDraft;
  compat_key: SecretDraft;
  ollama_url: string;
  compat_url: string;
}

export function AiSection({ settings }: { settings: Settings }) {
  const ai = settings.ai;
  const save = useSaveSettings();
  const { draft, set, settle } = useDrafts<Drafts>();
  const provider = draft.provider ?? ai.provider ?? "";
  const model = draft.model ?? ai.model ?? "";
  const limit = draft.limit ?? (ai.monthly_limit_usd === null ? "" : String(ai.monthly_limit_usd));
  const sendTags = draft.send_tags ?? ai.ai_send_tags;
  const batch = draft.batch ?? ai.ai_mode === "batch";
  const lookup = draft.barcode_lookup ?? ai.barcode_lookup;
  const ollama = draft.ollama_url ?? ai.ollama_url ?? "";
  const compat = draft.compat_url ?? ai.compat_url ?? "";
  const parsed = parseLimit(limit);
  // Rises on every save that touches an address or key, so earlier test results stop applying.
  const [revision, setRevision] = useState(0);

  // Only the fields of the service on screen are saved; a pending change on another one is left alone.
  const changes: SettingsIn = only({
    ai_provider: (provider || null) === ai.provider ? undefined : provider || null,
    ai_model: textChange(ai.model, model),
    ai_send_tags: sendTags === ai.ai_send_tags ? undefined : sendTags,
    ai_mode: batch === (ai.ai_mode === "batch") ? undefined : batch ? "batch" : "continuous",
    barcode_lookup: lookup === ai.barcode_lookup ? undefined : lookup,
    monthly_limit_usd: parsed.ok && parsed.value !== ai.monthly_limit_usd ? parsed.value : undefined,
    anthropic_key: provider === "anthropic" ? secretChange(draft.anthropic_key) : undefined,
    openai_key: provider === "openai" ? secretChange(draft.openai_key) : undefined,
    gemini_key: provider === "gemini" ? secretChange(draft.gemini_key) : undefined,
    compat_key: provider === "openai_compat" ? secretChange(draft.compat_key) : undefined,
    ollama_url: provider === "ollama" ? textChange(ai.ollama_url, ollama, true) : undefined,
    compat_url: provider === "openai_compat" ? textChange(ai.compat_url, compat, true) : undefined,
  });
  const dirty = Object.keys(changes).length > 0;
  const blocked = !provider ? "Choose a service to test it." : dirty ? "Save your changes to test them." : null;
  const scope = [provider, revision, ai.provider, ai.ollama_url, ai.compat_url].join("|");
  const test = useTester(() => api.testService(provider as Provider), scope, blocked);

  function chooseProvider(next: Provider | "") {
    set("provider", next);
    // The model belongs to the service it was chosen for.
    set("model", next === (ai.provider ?? "") ? undefined : "");
  }

  return (
    <Section title="AI" intro="Reads your photos and suggests names and details. You approve everything before it is saved.">
      <SaveForm
        dirty={dirty}
        invalid={!parsed.ok}
        warnings={addressWarnings(ai, changes)}
        onSave={async () => {
          // Only what was submitted is settled; typing for a service that isn't shown stays put.
          const sent: Partial<Drafts> = {};
          for (const [field, key] of Object.entries(DRAFT_OF) as [keyof SettingsIn, keyof Drafts][]) {
            if (field in changes && key in draft) Object.assign(sent, { [key]: draft[key] });
          }
          await save(changes);
          settle(sent);
          if (Object.keys(changes).some((k) => k.endsWith("_key") || k.endsWith("_url"))) setRevision((r) => r + 1);
        }}
        actions={test.button}
        after={test.notice}
      >
        <SelectField label="Service" value={provider} onChange={(e) => chooseProvider(e.target.value as Provider | "")}>
          <option value="">Not chosen</option>
          {PROVIDERS.map(([v, name]) => <option key={v} value={v}>{name}</option>)}
        </SelectField>
        {provider === "anthropic" && <SecretField label="Anthropic key" saved={ai.anthropic_key.set} draft={draft.anthropic_key} onChange={(v) => set("anthropic_key", v)} />}
        {provider === "openai" && <SecretField label="OpenAI key" saved={ai.openai_key.set} draft={draft.openai_key} onChange={(v) => set("openai_key", v)} />}
        {provider === "gemini" && <SecretField label="Gemini key" saved={ai.gemini_key.set} draft={draft.gemini_key} onChange={(v) => set("gemini_key", v)} />}
        {provider === "ollama" && (
          <Field label="Ollama address" type="url" inputMode="url" autoComplete="off" placeholder="http://ollama.example.com:11434" value={ollama} onChange={(e) => set("ollama_url", e.target.value)} />
        )}
        {provider === "openai_compat" && (
          <>
            <Field label="Server address" type="url" inputMode="url" autoComplete="off" placeholder="https://ai.example.com/v1" value={compat} onChange={(e) => set("compat_url", e.target.value)} />
            <SecretField label="Server key" saved={ai.compat_key.set} draft={draft.compat_key} onChange={(v) => set("compat_key", v)} hint="Leave empty if the server needs none." />
          </>
        )}
        {provider && <Model key={provider} value={model} models={test.result?.models ?? []} onChange={(v) => set("model", v)} />}
        <Field
          label="Monthly limit (USD)"
          inputMode="decimal"
          autoComplete="off"
          value={limit}
          onChange={(e) => set("limit", e.target.value)}
          error={parsed.ok ? null : "Enter an amount like 5 or 12.50, or leave it empty for no limit."}
          hint={parsed.ok ? "Leave empty for no limit." : undefined}
        />
        {provider === "gemini" && (
          <Notice>With a free Gemini key, Google may use your photos to improve its products. Use a paid key to prevent that.</Notice>
        )}
        <div className="check">
          <input id="send-tags" type="checkbox" aria-describedby="send-tags-hint" checked={sendTags} onChange={(e) => set("send_tags", e.target.checked)} />
          <div>
            <label htmlFor="send-tags">Use my Homebox tags</label>
            <p className="hint" id="send-tags-hint">Tag names from the collection go to the AI service with each photo.</p>
          </div>
        </div>
        <div className="check">
          <input id="batch-mode" type="checkbox" aria-describedby="batch-mode-hint" checked={batch} onChange={(e) => set("batch", e.target.checked)} />
          <div>
            <label htmlFor="batch-mode">Batch AI for new shoots</label>
            <p className="hint" id="batch-mode-hint">Photos are read when you press Finish or Read now. Each shoot can change this.</p>
          </div>
        </div>
        <div className="check">
          <input id="barcode-lookup" type="checkbox" checked={lookup} onChange={(e) => set("barcode_lookup", e.target.checked)} />
          <div>
            <label htmlFor="barcode-lookup">Look up barcodes through Homebox. The number is sent to public product databases.</label>
          </div>
        </div>
      </SaveForm>
      <div className="stack-s">
        <h3>What is sent with each photo</h3>
        <WhatsSent inline />
      </div>
      <UsagePanel />
      <PriceTable />
    </Section>
  );
}
