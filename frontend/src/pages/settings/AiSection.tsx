import { useState } from "react";
import { api } from "../../api/client.ts";
import type { Provider, Settings, SettingsIn } from "../../api/types.ts";
import { Field, SelectField } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { SecretField } from "../../components/SecretField.tsx";
import { only, secretChange, textChange } from "../../lib/diff.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { useTester } from "./useTester.tsx";
import { addressWarnings, useSaveSettings } from "./save.ts";

const PROVIDERS: [Provider, string][] = [
  ["anthropic", "Anthropic"],
  ["openai", "OpenAI"],
  ["gemini", "Gemini"],
  ["ollama", "Ollama"],
  ["openai_compat", "OpenAI-compatible server"],
];
const OTHER = "__other__";

function Model({ value, models, onChange }: { value: string; models: string[]; onChange: (v: string) => void }) {
  const [typing, setTyping] = useState(false);
  if (models.length === 0) {
    return <Field label="Model" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} hint="Run Test to pick from a list." />;
  }
  const listed = models.includes(value);
  const options = value && !listed ? [value, ...models] : models;
  return (
    <div className="stack-s">
      <SelectField label="Model" value={typing ? OTHER : value} onChange={(e) => (e.target.value === OTHER ? setTyping(true) : (setTyping(false), onChange(e.target.value)))}>
        {value === "" && <option value="">Choose a model</option>}
        {options.map((m) => <option key={m} value={m}>{m}</option>)}
        <option value={OTHER}>Other, type it</option>
      </SelectField>
      {typing && <Field label="Model name" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} />}
    </div>
  );
}

export function AiSection({ settings }: { settings: Settings }) {
  const ai = settings.ai;
  const save = useSaveSettings();
  const [provider, setProvider] = useState<Provider | "">(ai.provider ?? "");
  const [model, setModel] = useState(ai.model ?? "");
  const [limit, setLimit] = useState(ai.monthly_limit_usd === null ? "" : String(ai.monthly_limit_usd));
  const [keys, setKeys] = useState<Record<"anthropic_key" | "openai_key" | "gemini_key" | "compat_key", SecretDraft>>({
    anthropic_key: undefined, openai_key: undefined, gemini_key: undefined, compat_key: undefined,
  });
  const [ollama, setOllama] = useState(ai.ollama_url ?? "");
  const [compat, setCompat] = useState(ai.compat_url ?? "");
  const [models, setModels] = useState<string[]>([]);
  const setKey = (k: keyof typeof keys) => (v: SecretDraft) => setKeys((cur) => ({ ...cur, [k]: v }));

  const limitNumber = limit.trim() === "" ? null : Number(limit);
  const changes: SettingsIn = only({
    ai_provider: (provider || null) === ai.provider ? undefined : provider || null,
    ai_model: textChange(ai.model, model),
    monthly_limit_usd: limitNumber === ai.monthly_limit_usd || Number.isNaN(limitNumber) ? undefined : limitNumber,
    anthropic_key: secretChange(keys.anthropic_key),
    openai_key: secretChange(keys.openai_key),
    gemini_key: secretChange(keys.gemini_key),
    compat_key: secretChange(keys.compat_key),
    ollama_url: textChange(ai.ollama_url, ollama),
    compat_url: textChange(ai.compat_url, compat),
  });
  const dirty = Object.keys(changes).length > 0;
  const test = useTester(() => api.testService(provider as Provider), dirty || !provider || provider !== ai.provider, (r) => r.models && setModels(r.models));

  return (
    <Section title="AI" intro="Reads your photos and suggests names and details. You approve everything before it is saved.">
      <SaveForm
        dirty={dirty}
        warnings={addressWarnings(ai, changes)}
        onSave={async () => {
          await save(changes);
          setKeys({ anthropic_key: undefined, openai_key: undefined, gemini_key: undefined, compat_key: undefined });
        }}
        actions={test.button}
        after={test.notice}
      >
        <SelectField label="Service" value={provider} onChange={(e) => setProvider(e.target.value as Provider | "")}>
          <option value="">Not chosen</option>
          {PROVIDERS.map(([v, name]) => <option key={v} value={v}>{name}</option>)}
        </SelectField>
        {provider === "anthropic" && <SecretField label="Anthropic key" saved={ai.anthropic_key.set} draft={keys.anthropic_key} onChange={setKey("anthropic_key")} />}
        {provider === "openai" && <SecretField label="OpenAI key" saved={ai.openai_key.set} draft={keys.openai_key} onChange={setKey("openai_key")} />}
        {provider === "gemini" && <SecretField label="Gemini key" saved={ai.gemini_key.set} draft={keys.gemini_key} onChange={setKey("gemini_key")} />}
        {provider === "ollama" && (
          <Field label="Ollama address" type="url" inputMode="url" autoComplete="off" placeholder="http://ollama.example.com:11434" value={ollama} onChange={(e) => setOllama(e.target.value)} />
        )}
        {provider === "openai_compat" && (
          <>
            <Field label="Server address" type="url" inputMode="url" autoComplete="off" placeholder="https://ai.example.com/v1" value={compat} onChange={(e) => setCompat(e.target.value)} />
            <SecretField label="Server key" saved={ai.compat_key.set} draft={keys.compat_key} onChange={setKey("compat_key")} hint="Leave empty if the server needs none." />
          </>
        )}
        {provider && <Model value={model} models={models} onChange={setModel} />}
        <Field
          label="Monthly limit (USD)"
          type="number"
          inputMode="decimal"
          min={0}
          step="any"
          value={limit}
          onChange={(e) => setLimit(e.target.value)}
          hint="Leave empty for no limit."
        />
      </SaveForm>
    </Section>
  );
}
