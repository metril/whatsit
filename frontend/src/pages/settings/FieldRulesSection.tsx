import { useRef, useState } from "react";
import type { BuiltIn, CustomRule, FieldRules, Settings } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Field } from "../../components/Field.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { useSaveSettings } from "./save.ts";

export const MAX_CUSTOM = 10;
const BUILT_IN: [BuiltIn, string][] = [
  ["name", "Name"],
  ["description", "Description"],
  ["manufacturer", "Maker"],
  ["model_number", "Model"],
  ["serial_number", "Serial number"],
  ["size", "Size"],
  ["quantity", "How many"],
  ["notes", "Notes"],
  ["tags", "Tags"],
];

interface Row extends CustomRule {
  key: number;
}

/** What would be sent: empty rules and empty rows leave out. */
function cleaned(fields: Partial<Record<BuiltIn, string>>, custom: CustomRule[]): FieldRules {
  const kept: Partial<Record<BuiltIn, string>> = {};
  for (const [k] of BUILT_IN) {
    const v = (fields[k] ?? "").trim();
    if (v) kept[k] = v;
  }
  return {
    fields: kept,
    custom: custom.map((c) => ({ name: c.name.trim(), rule: c.rule.trim() })).filter((c) => c.name || c.rule),
  };
}

export function FieldRulesSection({ settings }: { settings: Settings }) {
  const saved = settings.field_rules;
  const save = useSaveSettings();
  const next = useRef(0);
  const seed = (rules: CustomRule[]): Row[] => rules.map((r) => ({ ...r, key: next.current++ }));
  const [fields, setFields] = useState<Partial<Record<BuiltIn, string>>>(saved.fields);
  const [custom, setCustom] = useState<Row[]>(() => seed(saved.custom));
  const head = useRef<HTMLHeadingElement>(null);
  const added = useRef<number | null>(null);

  const now = cleaned(fields, custom);
  const dirty = JSON.stringify(now) !== JSON.stringify(cleaned(saved.fields, saved.custom));
  const names = now.custom.map((c) => c.name.toLowerCase());
  const nameless = now.custom.some((c) => !c.name);
  const duplicate = new Set(names).size !== names.length;
  const error = nameless ? "Every custom field needs a name." : duplicate ? "Custom field names must differ, ignoring capital letters." : null;
  const count = custom.length;
  const edit = (key: number, change: Partial<CustomRule>) => setCustom((rows) => rows.map((r) => (r.key === key ? { ...r, ...change } : r)));

  return (
    <Section title="Field rules" intro="Tell the AI how to fill a field, and which of your own Homebox fields it may fill. You still approve everything.">
      <SaveForm
        dirty={dirty}
        invalid={error !== null}
        onSave={async () => {
          await save({ field_rules: now });
        }}
      >
        <div className="stack-s">
          <h3>Built-in fields</h3>
          {BUILT_IN.map(([key, label]) => (
            <Field
              key={key}
              label={label}
              value={fields[key] ?? ""}
              maxLength={300}
              autoComplete="off"
              placeholder="No rule"
              onChange={(e) => setFields((f) => ({ ...f, [key]: e.target.value }))}
            />
          ))}
        </div>
        <div className="stack-s">
          <h3 tabIndex={-1} ref={head}>Custom fields</h3>
          <p className="hint">Your own Homebox fields the AI may fill. It only adds a value where the item has none.</p>
          {custom.map((c, i) => (
            <div className="custom-rule" key={c.key} role="group" aria-label={`Custom field ${i + 1}`}>
              <Field
                label={`Custom field ${i + 1} name`}
                value={c.name}
                maxLength={100}
                autoComplete="off"
                ref={(el) => {
                  if (el && added.current === c.key) {
                    added.current = null;
                    el.focus();
                  }
                }}
                onChange={(e) => edit(c.key, { name: e.target.value })}
              />
              <Field label={`Custom field ${i + 1} rule`} value={c.rule} maxLength={300} autoComplete="off" onChange={(e) => edit(c.key, { rule: e.target.value })} />
              <Button
                variant="quiet"
                aria-label={`Remove ${c.name.trim() || `custom field ${i + 1}`}`}
                onClick={() => {
                  setCustom((rows) => rows.filter((r) => r.key !== c.key));
                  setTimeout(() => head.current?.focus(), 0);
                }}
              >
                Remove
              </Button>
            </div>
          ))}
          {error && <p className="field-error" role="alert">{error}</p>}
          <p className="hint">{count} of {MAX_CUSTOM} custom fields</p>
          <div className="row">
            <Button
              unavailable={count >= MAX_CUSTOM}
              onClick={() => {
                const key = next.current++;
                added.current = key;
                setCustom((rows) => [...rows, { key, name: "", rule: "" }]);
              }}
            >
              Add a custom field
            </Button>
          </div>
        </div>
      </SaveForm>
    </Section>
  );
}
