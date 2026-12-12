import { useState } from "react";
import { Field, SelectField } from "../../components/Field.tsx";

const OTHER = "__other__";

/** A list filled by Test, with a typed entry as the fallback. */
export function Model({ value, models, onChange }: { value: string; models: string[]; onChange: (v: string) => void }) {
  const [typing, setTyping] = useState(false);
  if (models.length === 0) {
    return <Field label="Model" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} hint="Run Test to pick from a list." />;
  }
  const options = value && !models.includes(value) ? [value, ...models] : models;
  return (
    <div className="stack-s">
      <SelectField
        label="Model"
        value={typing ? OTHER : value}
        onChange={(e) => {
          if (e.target.value === OTHER) return setTyping(true);
          setTyping(false);
          onChange(e.target.value);
        }}
      >
        {value === "" && <option value="">Choose a model</option>}
        {options.map((m) => <option key={m} value={m}>{m}</option>)}
        <option value={OTHER}>Other, type it</option>
      </SelectField>
      {typing && <Field label="Model name" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} />}
    </div>
  );
}
