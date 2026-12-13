import { useState } from "react";
import { api } from "../../api/client.ts";
import type { Settings, SettingsIn } from "../../api/types.ts";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { SecretField } from "../../components/SecretField.tsx";
import { useDrafts } from "../../lib/drafts.ts";
import { only, secretChange, textChange } from "../../lib/diff.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { LabelTape } from "./LabelTape.tsx";
import { useTester } from "./useTester.tsx";
import { addressWarnings, useSaveSettings } from "./save.ts";

interface Drafts {
  labelmaker_url: string;
  labelmaker_key: SecretDraft;
}

export function LabelMakerSection({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const { draft, set, settle } = useDrafts<Drafts>();
  const url = draft.labelmaker_url ?? settings.labelmaker_url ?? "";
  const changes: SettingsIn = only({
    labelmaker_url: textChange(settings.labelmaker_url, url, true),
    labelmaker_key: secretChange(draft.labelmaker_key),
  });
  const dirty = Object.keys(changes).length > 0;
  const [revision, setRevision] = useState(0); // rises on every save, so an earlier test result stops applying
  const blocked = dirty ? "Save your changes to test them." : null;
  const scope = `${settings.labelmaker_url}|${revision}`;
  const test = useTester(() => api.testService("labelmaker"), scope, blocked);
  return (
    <Section title="Label maker" intro="The label printing service that makes your labels.">
      <SaveForm
        dirty={dirty}
        warnings={addressWarnings(settings, changes)}
        onSave={async () => {
          const sent: Partial<Drafts> = {};
          if ("labelmaker_url" in changes && "labelmaker_url" in draft) sent.labelmaker_url = draft.labelmaker_url;
          if ("labelmaker_key" in changes && "labelmaker_key" in draft) sent.labelmaker_key = draft.labelmaker_key;
          await save(changes);
          settle(sent);
          setRevision((r) => r + 1);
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
          onChange={(e) => set("labelmaker_url", e.target.value)}
        />
        <SecretField label="Key" saved={settings.labelmaker_key.set} draft={draft.labelmaker_key} onChange={(v) => set("labelmaker_key", v)} />
      </SaveForm>
      {settings.labelmaker_url && settings.labelmaker_key.set && !dirty && <LabelTape settings={settings} />}
    </Section>
  );
}
