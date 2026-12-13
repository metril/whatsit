import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, docThumbUrl } from "../api/client.ts";
import { useAiStatus, useConnections, useDocChoices, useReceipts } from "../api/query.ts";
import type { DocState, DocSummary } from "../api/types.ts";
import { Button } from "../components/Button.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { useAction } from "../lib/useAction.ts";

const STATE: Partial<Record<DocState, string>> = {
  queued: "Waiting",
  matching: "Matching",
  failed: "Needs attention",
  saving: "Saving",
  saved: "Saved",
};

function Card({ r }: { r: DocSummary }) {
  const [noThumb, setNoThumb] = useState(false);
  const meta = [r.created?.slice(0, 10), r.sender].filter(Boolean).join(" · ");
  return (
    <li className="doc-card">
      {noThumb ? <span className="doc-thumb doc-thumb-none" aria-hidden="true" /> : <img className="doc-thumb" src={docThumbUrl(r.id)} alt="" loading="lazy" onError={() => setNoThumb(true)} />}
      <div className="doc-info">
        <h2 className="doc-title"><Link to={`/documents/${r.id}`}>{r.title}</Link></h2>
        {meta && <p className="muted">{meta}</p>}
        <p>{r.matched} of {r.total} {r.total === 1 ? "line" : "lines"} matched</p>
        {r.problem && <p>{r.problem}</p>}
        {STATE[r.state] && <p><span className="tag">{STATE[r.state]}</span></p>}
      </div>
    </li>
  );
}

export function Documents() {
  const client = useQueryClient();
  const conns = useConnections();
  const paperless = conns.data?.paperless;
  const connected = !!paperless?.connected && !paperless.needs_reconnect;
  const choices = useDocChoices(connected);
  const list = useReceipts();
  const check = useAction();
  const paused = useAiStatus().data?.paused;

  const off = choices.data && (!choices.data.collection_id || (choices.data.tag_ids.length === 0 && choices.data.type_ids.length === 0));
  const receipts = list.data?.receipts ?? [];

  async function checkNow() {
    if (check.state.status === "busy") return;
    const done = await check.run(api.checkDocuments);
    if (done) await client.invalidateQueries({ queryKey: ["documents"] });
  }

  let top;
  if (conns.isError) top = <Problem error={conns.error} onRetry={() => void conns.refetch()} />;
  else if (!paperless) top = <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>;
  else if (!paperless.connected) top = <Notice>Connect Paperless first, then choose which documents to match. <Link to="/connections">Open Connections</Link></Notice>;
  else if (paperless.needs_reconnect) top = <Notice tone="error">Paperless no longer accepts your key. It may have expired. <Link to="/connections">Open Connections</Link> and paste a new one.</Notice>;
  else if (choices.isError) top = <Problem error={choices.error} onRetry={() => void choices.refetch()} />;
  else if (!choices.data) top = <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>;
  else if (off) top = <Notice>Matching is off until you choose Paperless tags or types. <Link to="/connections">Open Connections</Link></Notice>;

  const active = connected && choices.data && !off;
  return (
    <div className="page">
      <div className="page-head">
        <h1>Documents</h1>
        <p className="lede">Receipts and manuals from Paperless, matched to your items. Nothing reaches Homebox until you approve it.</p>
        {active && (
          <div className="row">
            <Button busy={check.state.status === "busy" || !!list.data?.checking} onClick={() => void checkNow()}>
              {list.data?.checking ? "Checking…" : "Check now"}
            </Button>
          </div>
        )}
      </div>
      {top}
      {active && choices.data?.unreachable && <Notice>Paperless can't be reached just now. Documents already found are shown below.</Notice>}
      {paused && receipts.some((r) => r.state === "queued") && <Notice>{paused.message}</Notice>}
      {check.state.status === "error" && <Notice tone="error">{check.state.message}</Notice>}
      {list.data?.problem && !paperless?.needs_reconnect && <Notice tone="error">{list.data.problem}</Notice>}
      {list.isError && <Problem error={list.error} onRetry={() => void list.refetch()} />}
      {!list.data && !list.isError && !top && <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>}
      {list.data && receipts.length === 0 && active && <p className="muted">Nothing to look at yet. New documents show up here after a check.</p>}
      {receipts.length > 0 && (
        <ul className="doc-list" aria-label="Documents">
          {receipts.map((r) => <Card key={r.id} r={r} />)}
        </ul>
      )}
    </div>
  );
}
