import type { Settings, SettingsIn } from "../../api/types.ts";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { useDrafts } from "../../lib/drafts.ts";
import { only } from "../../lib/diff.ts";
import { useSaveSettings } from "./save.ts";

export const KEEP_MIN = 1;
export const KEEP_MAX = 365;

interface Drafts {
  days: string;
}

/** Whole days within the allowed range, or null. */
function parseDays(text: string): number | null {
  const t = text.trim();
  if (!/^\d+$/.test(t)) return null;
  const n = Number(t);
  return n >= KEEP_MIN && n <= KEEP_MAX ? n : null;
}

export function PhotosSection({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const { draft, set, settle } = useDrafts<Drafts>();
  const text = draft.days ?? String(settings.photo_keep_days);
  const days = parseDays(text);
  const changes: SettingsIn = only({ photo_keep_days: days !== null && days !== settings.photo_keep_days ? days : undefined });
  const dirty = Object.keys(changes).length > 0;
  return (
    <Section title="Photos" intro="Photos on this server are deleted some days after their items are saved.">
      {settings.photos_note && <p>{settings.photos_note}</p>}
      <SaveForm
        dirty={dirty}
        invalid={days === null}
        onSave={async () => {
          await save(changes);
          settle({ days: draft.days });
        }}
      >
        <Field
          label="Keep photos for"
          inputMode="numeric"
          autoComplete="off"
          value={text}
          onChange={(e) => set("days", e.target.value)}
          error={days === null ? `Enter a whole number of days from ${KEEP_MIN} to ${KEEP_MAX}.` : null}
          hint={days === null ? undefined : `days after saving (${KEEP_MIN} to ${KEEP_MAX}). Homebox keeps its own copies. Photos of items that were never saved are never deleted.`}
        />
      </SaveForm>
    </Section>
  );
}
