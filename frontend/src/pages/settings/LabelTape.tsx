import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client.ts";
import type { Settings } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { SelectField } from "../../components/Field.tsx";
import { Notice } from "../../components/Notice.tsx";
import { tapeKey, tapeName } from "../../lib/tape.ts";
import { useSaveSettings } from "./save.ts";

/** The tape in the label maker, chosen from the list the label maker gives. Shown once it is connected. */
export function LabelTape({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const tapes = useQuery({ queryKey: ["tapes", settings.labelmaker_url], queryFn: api.tapes, retry: false });
  const [picked, setPicked] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  if (tapes.isError) return <Notice tone="error">{tapes.error.message}</Notice>;
  if (!tapes.data) return null;
  const current = tapeKey(settings.label_tape);
  const list = tapes.data.some((t) => tapeKey(t) === current) ? tapes.data : [settings.label_tape, ...tapes.data];
  const value = picked ?? current;
  return (
    <div className="stack-s">
      <SelectField label="Tape" hint="The tape that is in the label maker." value={value} onChange={(e) => setPicked(e.target.value)}>
        {list.map((t) => (
          <option key={tapeKey(t)} value={tapeKey(t)}>{tapeName(t)}</option>
        ))}
      </SelectField>
      {problem && <p className="field-error" role="alert">{problem}</p>}
      <div>
        <Button
          busy={busy}
          unavailable={value === current}
          onClick={async () => {
            const tape = list.find((t) => tapeKey(t) === value);
            if (!tape) return;
            setBusy(true);
            setProblem(null);
            try {
              await save({ label_tape: tape });
              setPicked(null);
            } catch (e) {
              setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
            }
            setBusy(false);
          }}
        >
          Save tape
        </Button>
      </div>
    </div>
  );
}
