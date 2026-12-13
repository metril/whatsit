import { useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { api } from "../api/client.ts";
import { useCollections, useDocChoices } from "../api/query.ts";
import type { DocChoices, Named } from "../api/types.ts";
import { useAction } from "../lib/useAction.ts";
import { Button } from "./Button.tsx";
import { SelectField } from "./Field.tsx";
import { Notice } from "./Notice.tsx";
import { Problem } from "./Problem.tsx";

function Checks({ legend, all, on, onChange }: { legend: string; all: Named[]; on: number[]; onChange: (ids: number[]) => void }) {
  const id = useId();
  return (
    <fieldset className="tag-picker">
      <legend>{legend}</legend>
      {all.length === 0 && <p className="muted">None in Paperless.</p>}
      {all.map((n) => (
        <div className="check" key={n.id}>
          <input id={`${id}-${n.id}`} type="checkbox" checked={on.includes(n.id)} onChange={(e) => onChange(e.target.checked ? [...on, n.id] : on.filter((x) => x !== n.id))} />
          <label htmlFor={`${id}-${n.id}`}>{n.name}</label>
        </div>
      ))}
    </fieldset>
  );
}

function Form({ saved }: { saved: DocChoices }) {
  const client = useQueryClient();
  const collections = useCollections();
  const save = useAction();
  const [collection, setCollection] = useState(saved.collection_id ?? "");
  const [tags, setTags] = useState(saved.tag_ids);
  const [types, setTypes] = useState(saved.type_ids);
  const [said, setSaid] = useState(false);
  const heading = useId();
  const list = collections.data?.collections ?? [];
  const unchanged = collection === (saved.collection_id ?? "") && tags.join() === saved.tag_ids.join() && types.join() === saved.type_ids.join();
  const touch = () => setSaid(false);

  async function submit() {
    if (save.state.status === "busy") return;
    setSaid(false);
    const done = await save.run(() => api.setDocumentChoices({ collection_id: collection, tag_ids: tags, type_ids: types }));
    if (!done) return;
    setSaid(true);
    client.setQueryData(["doc-choices"], done.value);
    void client.invalidateQueries({ queryKey: ["documents"] });
  }

  return (
    <div className="doc-choices stack-s" role="group" aria-labelledby={heading}>
      <h3 id={heading}>Documents to match</h3>
      <p className="muted">Only documents with these tags or types are sent to the AI provider. Matching is off until you choose some.</p>
      {saved.unreachable && <Notice>Paperless can't be reached just now, so the lists below may be out of date. Your saved choices are kept.</Notice>}
      {saved.problem && <Notice tone="error">{saved.problem}</Notice>}
      <SelectField label="Collection" value={collection} onChange={(e) => { setCollection(e.target.value); touch(); }} hint="Matches are made against the items in this collection.">
        <option value="">Choose a collection</option>
        {list.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </SelectField>
      <Checks legend="Tags" all={saved.tags} on={tags} onChange={(v) => { setTags(v); touch(); }} />
      <Checks legend="Types" all={saved.types} on={types} onChange={(v) => { setTypes(v); touch(); }} />
      <div className="row">
        <Button variant="primary" busy={save.state.status === "busy"} unavailable={!collection || unchanged} onClick={() => void submit()}>Save choices</Button>
        {said && <span role="status">Saved.</span>}
      </div>
      {save.state.status === "error" && <Notice tone="error">{save.state.message}</Notice>}
    </div>
  );
}

/** Which Paperless documents are looked at: one collection, and the tags or types that mark them. */
export function DocumentChoices() {
  const q = useDocChoices();
  if (q.isError) return <Problem error={q.error} onRetry={() => void q.refetch()} />;
  if (!q.data) return <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /></div>;
  return <Form saved={q.data} />;
}
