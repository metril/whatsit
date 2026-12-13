import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, docThumbUrl } from "../api/client.ts";
import { useAiStatus, useReceipt } from "../api/query.ts";
import type { DocReceipt } from "../api/types.ts";
import { newId } from "../capture/outbox.ts";
import { Button } from "../components/Button.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { ReceiptLine } from "../components/ReceiptLine.tsx";
import { useAction } from "../lib/useAction.ts";

const WORKING: Record<string, string> = {
  queued: "Waiting its turn to be read.",
  matching: "The AI is matching its lines to your items.",
  saving: "Saving to Homebox. This can take a minute.",
};

function Thumb({ id, title }: { id: string; title: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <p className="picture-note">No preview.</p>;
  return <img className="picture doc-thumb" src={docThumbUrl(id)} alt={`First page of ${title}`} loading="lazy" onError={() => setFailed(true)} />;
}

export function Receipt() {
  const { receiptId = "" } = useParams();
  const client = useQueryClient();
  const navigate = useNavigate();
  const q = useReceipt(receiptId);
  const approve = useAction();
  const retry = useAction();
  const dismiss = useAction();
  const [asking, setAsking] = useState(false);
  const request = useRef<string | null>(null); // one per press, kept until it works
  const r = q.data;
  const paused = useAiStatus().data?.paused;

  const put = (made: DocReceipt) => {
    client.setQueryData(["document", receiptId], made);
    void client.invalidateQueries({ queryKey: ["documents"] });
  };
  // A refusal usually means the receipt changed meanwhile: read it again.
  const refresh = () => void client.invalidateQueries({ queryKey: ["document", receiptId] });

  async function doApprove() {
    if (!r || approve.state.status === "busy") return;
    request.current ??= newId();
    const done = await approve.run(() => api.approveReceipt(r.id, r.revision, request.current!));
    if (done) {
      request.current = null;
      put(done.value);
    } else refresh();
  }
  async function doRetry() {
    const done = await retry.run(() => api.retryReceipt(receiptId));
    if (done) put(done.value);
    else refresh();
  }
  async function doDismiss() {
    if (!r) return;
    setAsking(false);
    const done = await dismiss.run(() => api.dismissReceipt(r.id, r.revision));
    if (!done) return refresh();
    put(done.value);
    navigate("/documents");
  }

  const gone = q.error instanceof ApiError && q.error.status === 404;
  const matched = r?.lines.filter((l) => l.item).length ?? 0;
  const linked = r?.lines.filter((l) => l.state === "saved").length ?? 0;
  const failedLines = r?.lines.some((l) => l.state === "failed") ?? false;
  const editable = r?.state === "ready";
  const working = r ? WORKING[r.state] : undefined;
  const message = [approve, retry, dismiss].map((a) => (a.state.status === "error" ? a.state.message : null)).find(Boolean);

  return (
    <div className="page receipt-page">
      <div className="page-head">
        <h1>{r?.title ?? "Receipt"}</h1>
        <div className="row">
          <Link className="btn" to="/documents">Back to documents</Link>
          {r && /^https?:\/\//i.test(r.link) && <a className="btn" href={r.link} target="_blank" rel="noopener noreferrer">Open in Paperless</a>}
        </div>
      </div>
      {gone && <Notice tone="error">This document isn't here any more.</Notice>}
      {q.isError && !gone && <Problem error={q.error} onRetry={() => void q.refetch()} />}
      {!r && !q.isError && <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>}
      {r && (
        <div className="receipt">
          <div className="receipt-side">
            <Thumb id={r.id} title={r.title} />
            <p className="muted">{[r.created?.slice(0, 10), r.sender].filter(Boolean).join(" · ")}</p>
          </div>
          <div className="receipt-main stack">
            {working && <Notice>{working}</Notice>}
            {r.state === "queued" && paused && <Notice>{paused.message}</Notice>}
            {r.state === "saved" && <Notice tone="ok">Saved to Homebox.</Notice>}
            {r.state === "dismissed" && <Notice>You said this isn't for any item.</Notice>}
            {r.problem && <Notice tone={r.state === "failed" ? "error" : "info"}>{r.problem}</Notice>}
            {r.lines.length === 0 && (r.state === "ready" || r.state === "saved") && <p className="muted">No lines were found on this document.</p>}
            {r.lines.length > 0 && (
              <ul className="rlines" aria-label="Lines">
                {r.lines.map((l) => (
                  <ReceiptLine
                    key={l.id}
                    receiptId={r.id}
                    line={l}
                    editable={editable}
                    onRetry={() => void doRetry()}
                    onChange={(itemId, replace) =>
                      api.setLine(r.id, l.id, { revision: r.revision, item_id: itemId, replace }).then(put, (e: unknown) => {
                        refresh();
                        throw e;
                      })
                    }
                  />
                ))}
              </ul>
            )}
            {message && <Notice tone="error">{message}</Notice>}
            <div className="row receipt-actions">
              {editable && (
                <Button variant="primary" busy={approve.state.status === "busy"} unavailable={matched === 0} onClick={() => void doApprove()}>
                  Approve receipt
                </Button>
              )}
              {editable && matched === 0 && <span className="muted">Choose an item for at least one line first.</span>}
              {(r.state === "failed" || r.state === "saving") && !failedLines && (
                <Button variant="primary" busy={retry.state.status === "busy"} onClick={() => void doRetry()}>Try again</Button>
              )}
              {(r.state === "ready" || r.state === "failed") && (
                <Button variant="quiet" busy={dismiss.state.status === "busy"} onClick={() => setAsking(true)}>Not for any item</Button>
              )}
            </div>
          </div>
        </div>
      )}
      {asking && (
        <Dialog title="Not for any item?" onClose={() => setAsking(false)}>
          {linked === 0 ? (
            <p>This document leaves your list. Nothing is written to Homebox.</p>
          ) : (
            <p>
              {linked} {linked === 1 ? "line is" : "lines are"} already linked in Homebox and {linked === 1 ? "stays" : "stay"} linked. Nothing more is written.
            </p>
          )}
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setAsking(false)}>Cancel</Button>
            <Button variant="danger" onClick={() => void doDismiss()}>Not for any item</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
