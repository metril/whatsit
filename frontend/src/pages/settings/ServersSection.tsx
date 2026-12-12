import { useState } from "react";
import type { Settings, SettingsIn } from "../../api/types.ts";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { only, textChange } from "../../lib/diff.ts";
import { addressWarnings, useSaveSettings } from "./save.ts";

export function ServersSection({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const [homebox, setHomebox] = useState(settings.homebox_url ?? "");
  const [paperless, setPaperless] = useState(settings.paperless_url ?? "");
  const changes: SettingsIn = only({
    homebox_url: textChange(settings.homebox_url, homebox),
    paperless_url: textChange(settings.paperless_url, paperless),
  });
  return (
    <Section title="Servers" intro="Where Homebox and Paperless live. Each person then connects their own account.">
      <SaveForm
        dirty={Object.keys(changes).length > 0}
        warnings={addressWarnings(settings, changes)}
        onSave={() => save(changes)}
      >
        <Field
          label="Homebox address"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://homebox.example.com"
          value={homebox}
          onChange={(e) => setHomebox(e.target.value)}
        />
        <Field
          label="Paperless address"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://paperless.example.com"
          value={paperless}
          onChange={(e) => setPaperless(e.target.value)}
          hint="Each server is checked when someone connects their account."
        />
      </SaveForm>
    </Section>
  );
}
