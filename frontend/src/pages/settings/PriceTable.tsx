import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client.ts";
import { usePrices } from "../../api/query.ts";
import type { Price, PriceIn } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Notice } from "../../components/Notice.tsx";
import { useAction } from "../../lib/useAction.ts";
import { longDate, parsePrice } from "../../lib/money.ts";

type Priced = PriceIn["provider"];
const NAMES: Record<Priced, string> = { anthropic: "Anthropic", openai: "OpenAI", gemini: "Gemini", openai_compat: "OpenAI-compatible server" };
const ORDER = Object.keys(NAMES) as Priced[];
const BAD = "Enter a price from 0 to 10000.";

/** Dollars per million tokens. The defaults stay on the server, so only changes are saved. */
export function PriceTable() {
  const prices = usePrices();
  const client = useQueryClient();
  const { state, run } = useAction();
  if (prices.isPending) return null;
  if (prices.isError) return <Notice tone="error">Could not read the prices.</Notice>;

  const save = async (body: PriceIn) =>
    (await run(async () => {
      client.setQueryData(["prices"], await api.savePrice(body));
      void client.invalidateQueries({ queryKey: ["usage"] }); // a price can make "no price" calls countable
    })) !== undefined;
  const rows = prices.data.prices.filter((p): p is Price & { provider: Priced } => p.provider !== "ollama");
  return (
    <div className="stack-s">
      <h3>Prices</h3>
      <p className="hint">Checked {longDate(prices.data.checked)}. Change a price if your provider's differs.</p>
      <p className="hint">Dollars per million tokens. A model without a price cannot be used while a monthly limit is set.</p>
      <div className="ledger-wrap">
        <table className="ledger">
          <caption className="sr-only">Prices in dollars per million tokens</caption>
          <thead>
            <tr><th scope="col">Model</th><th scope="col">Input</th><th scope="col">Output</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
          </thead>
          <tbody>
            {ORDER.flatMap((provider) => {
              const mine = rows.filter((r) => r.provider === provider);
              if (mine.length === 0) return [];
              return [
                <tr key={provider} className="group"><th scope="colgroup" colSpan={4}>{NAMES[provider]}</th></tr>,
                ...mine.map((r) => (
                  <PriceRow key={`${r.provider}:${r.model}:${r.input_usd}:${r.output_usd}:${r.edited}`} row={r} busy={state.status === "busy"} onSave={save} />
                )),
              ];
            })}
          </tbody>
        </table>
      </div>
      <AddPrice busy={state.status === "busy"} onSave={save} />
      {state.status === "error" && <Notice tone="error">{state.message}</Notice>}
    </div>
  );
}

function PriceRow({ row, busy, onSave }: { row: Price & { provider: Priced }; busy: boolean; onSave: (b: PriceIn) => unknown }) {
  const [input, setInput] = useState(String(row.input_usd));
  const [output, setOutput] = useState(String(row.output_usd));
  const i = parsePrice(input);
  const o = parsePrice(output);
  const bad = i === null || o === null;
  const changed = !bad && (i !== row.input_usd || o !== row.output_usd);
  const id = row.model;
  return (
    <tr>
      <th scope="row">
        {row.model} {row.edited && <span className="tag">Edited</span>}
      </th>
      <td><PriceInput label={`Input price for ${id}`} value={input} onChange={setInput} invalid={i === null} /></td>
      <td><PriceInput label={`Output price for ${id}`} value={output} onChange={setOutput} invalid={o === null} /></td>
      <td className="actions">
        <Button variant="primary" aria-label={`Save price for ${id}`} unavailable={!changed || busy} onClick={() => onSave({ provider: row.provider, model: row.model, input_usd: i, output_usd: o })}>Save</Button>
        {row.edited && (
          <Button variant="quiet" aria-label={`Reset price for ${id}`} unavailable={busy} onClick={() => onSave({ provider: row.provider, model: row.model, input_usd: null, output_usd: null })}>Reset</Button>
        )}
        {bad && <p className="field-error" role="alert">{BAD}</p>}
      </td>
    </tr>
  );
}

function PriceInput({ label, value, onChange, invalid }: { label: string; value: string; onChange: (v: string) => void; invalid: boolean }) {
  return (
    <input className="cell" aria-label={label} inputMode="decimal" autoComplete="off" value={value} aria-invalid={invalid || undefined} onChange={(e) => onChange(e.target.value)} />
  );
}

function AddPrice({ busy, onSave }: { busy: boolean; onSave: (b: PriceIn) => Promise<boolean> }) {
  const [provider, setProvider] = useState<Priced>("openai_compat");
  const [model, setModel] = useState("");
  const [input, setInput] = useState("");
  const [output, setOutput] = useState("");
  const i = parsePrice(input);
  const o = parsePrice(output);
  const ready = model.trim() !== "" && i !== null && o !== null;
  return (
    <fieldset className="add-price">
      <legend>Price another model</legend>
      <div className="row">
        <label className="cell-label">
          <span className="sr-only">Service for new price</span>
          <select className="cell" value={provider} onChange={(e) => setProvider(e.target.value as Priced)}>
            {ORDER.map((p) => <option key={p} value={p}>{NAMES[p]}</option>)}
          </select>
        </label>
        <input className="cell grow" aria-label="Model for new price" autoComplete="off" placeholder="model name" value={model} onChange={(e) => setModel(e.target.value)} />
        <PriceInput label="Input price for new model" value={input} onChange={setInput} invalid={input !== "" && i === null} />
        <PriceInput label="Output price for new model" value={output} onChange={setOutput} invalid={output !== "" && o === null} />
        <Button unavailable={!ready || busy} onClick={() => {
          // The fields stay until the server has taken the price.
          void onSave({ provider, model: model.trim(), input_usd: i, output_usd: o }).then((saved) => {
            if (saved) { setModel(""); setInput(""); setOutput(""); }
          });
        }}>Add price</Button>
      </div>
    </fieldset>
  );
}
