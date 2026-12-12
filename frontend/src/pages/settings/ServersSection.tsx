import type { Settings, SettingsIn } from "../../api/types.ts";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { useDrafts } from "../../lib/drafts.ts";
import { only, textChange } from "../../lib/diff.ts";
import { addressWarnings, useSaveSettings } from "./save.ts";

interface Drafts {
  homebox_url: string;
  paperless_url: string;
}

export function ServersSection({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const { draft, set, settle } = useDrafts<Drafts>();
  const homebox = draft.homebox_url ?? settings.homebox_url ?? "";
  const paperless = draft.paperless_url ?? settings.paperless_url ?? "";
  const changes: SettingsIn = only({
    homebox_url: textChange(settings.homebox_url, homebox, true),
    paperless_url: textChange(settings.paperless_url, paperless, true),
  });
  return (
    <Section title="Servers" intro="Where Homebox and Paperless live. Each person then connects their own account.">
      <SaveForm
        dirty={Object.keys(changes).length > 0}
        warnings={addressWarnings(settings, changes)}
        onSave={async () => {
          const sent = { ...draft };
          await save(changes);
          settle(sent);
        }}
      >
        <Field
          label="Homebox address"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://homebox.example.com"
          value={homebox}
          onChange={(e) => set("homebox_url", e.target.value)}
        />
        <Field
          label="Paperless address"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://paperless.example.com"
          value={paperless}
          onChange={(e) => set("paperless_url", e.target.value)}
          hint="Each server is checked when someone connects their account."
        />
      </SaveForm>
    </Section>
  );
}
