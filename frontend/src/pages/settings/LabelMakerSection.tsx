import { useState } from "react";
import { api } from "../../api/client.ts";
import type { Settings, SettingsIn } from "../../api/types.ts";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { SecretField } from "../../components/SecretField.tsx";
import { only, secretChange, textChange } from "../../lib/diff.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { useTester } from "./useTester.tsx";
import { addressWarnings, useSaveSettings } from "./save.ts";

export function LabelMakerSection({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const [url, setUrl] = useState(settings.labelmaker_url ?? "");
  const [key, setKey] = useState<SecretDraft>(undefined);
  const changes: SettingsIn = only({
    labelmaker_url: textChange(settings.labelmaker_url, url),
    labelmaker_key: secretChange(key),
  });
  const dirty = Object.keys(changes).length > 0;
  const test = useTester(() => api.testService("labelmaker"), dirty);
  return (
    <Section title="Label maker" intro="The label printing service that makes your labels.">
      <SaveForm
        dirty={dirty}
        warnings={addressWarnings(settings, changes)}
        onSave={async () => {
          await save(changes);
          setKey(undefined);
        }}
        actions={test.button}
        after={test.notice}
      >
        <Field
          label="Address"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://labels.example.com"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        <SecretField label="Key" saved={settings.labelmaker_key.set} draft={key} onChange={setKey} />
      </SaveForm>
    </Section>
  );
}
