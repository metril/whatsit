import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { livePrint, useAiStatus, useLabels } from "../api/query.ts";
import type { Label, LabelsOut } from "../api/types.ts";
import { AiPause } from "../components/AiPause.tsx";
import { Button } from "../components/Button.tsx";
import { LabelCard } from "../components/LabelCard.tsx";
import { Notice } from "../components/Notice.tsx";
import { PrintBar } from "../components/PrintBar.tsx";
import { Problem } from "../components/Problem.tsx";
import { StickView } from "../components/StickView.tsx";

/** The page clears the bottom bar by its real height, kept in --bars-h. */
function useBarsHeight() {
  const stop = useRef(() => {});
  return useCallback((el: HTMLDivElement | null) => {
    stop.current();
    const root = document.documentElement.style;
    stop.current = () => root.removeProperty("--bars-h");
    if (!el) return;
    const set = () => root.setProperty("--bars-h", `${el.offsetHeight}px`);
    set();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(set);
    watch.observe(el);
    stop.current = () => {
      watch.disconnect();
      root.removeProperty("--bars-h");
    };
  }, []);
}

export function Labels({ admin = false }: { admin?: boolean }) {
  const { sessionId = "" } = useParams();
  const client = useQueryClient();
  const q = useLabels(sessionId);
  const barsRef = useBarsHeight();
  const key = ["labels", sessionId];
  const out = q.data;
  const designing = out?.labels.some((l) => l.state === "designing") ?? false;
  const pause = useAiStatus(designing).data?.paused ?? null;
  const [said, setSaid] = useState("");
  const [sticking, setSticking] = useState(false);
  const was = useRef<{ designing: number; live: string | null }>({ designing: 0, live: null });
  useEffect(() => {
    // Read out only how things ended; the region itself is always there and starts empty.
    if (!out) return;
    const designing = out.labels.filter((l) => l.state === "designing").length;
    const live = livePrint(out)?.id ?? null;
    const last = out.prints.at(-1);
    if (was.current.designing > 0 && designing === 0) setSaid("Labels are ready.");
    else if (was.current.live && !live && last?.id === was.current.live && last.state === "done") setSaid(`Printed ${last.printed_ids.length} ${last.printed_ids.length === 1 ? "label" : "labels"}.`);
    was.current = { designing, live };
  }, [out]);

  const put = (made: Label): void => {
    client.setQueryData<LabelsOut>(key, (old) => (old ? { ...old, labels: old.labels.map((l) => (l.id === made.id ? made : l)) } : old));
  };
  const refresh = () => void client.invalidateQueries({ queryKey: key });
  // A refusal usually means someone else changed the label: show what is there now.
  const after = (act: Promise<Label>) => act.then(put).catch((e: unknown) => {
    refresh();
    throw e;
  });

  const off = q.error instanceof ApiError && q.error.code === "labelmaker_off";
  const print = out?.prints.at(-1) ?? null;
  return (
    <div className="page sheet-page">
      <div className="page-head">
        <h1>Labels</h1>
        <p className="lede">Tick the labels to print. Nothing prints until you press Print.</p>
        <div className="row">
          <Link className="btn" to={`/sessions/${sessionId}`}>Back to the sheet</Link>
          {print && print.printed_ids.length > 0 && <Button onClick={() => setSticking(true)}>Stick them on</Button>}
        </div>
      </div>
      <p className="sr-only" role="status">{said}</p>
      {pause && designing && <AiPause pause={pause} admin={admin} />}
      {off && <Notice tone="error">Ask an admin to connect the label maker.</Notice>}
      {q.isError && !off && <Problem error={q.error} onRetry={() => void q.refetch()} />}
      {!out && !q.isError && <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div>}
      {out && out.labels.length === 0 && (
        <div className="stack-s sheet-empty">
          <h2>No labels yet</h2>
          <p className="lede">Labels appear here once items are saved to Homebox.</p>
        </div>
      )}
      {out && out.labels.length > 0 && (
        <ol className="label-list" aria-label="Labels, in the order the items were shot">
          {out.labels.map((l) => (
            <LabelCard
              key={l.id}
              label={l}
              onPick={(on) => after(api.pickLabel(l.id, l.revision, on))}
              onAdjust={(words) => after(api.adjustLabel(l.id, l.revision, words))}
              onRetry={() => after(api.retryLabel(l.id, l.revision))}
            />
          ))}
        </ol>
      )}
      <div className="bottom-bars" ref={barsRef}>
        {out && (
          <PrintBar
            labels={out.labels}
            tape={out.tape}
            print={print}
            onPrint={async (requestId) => {
              try {
                const made = await api.print(sessionId, requestId);
                client.setQueryData<LabelsOut>(key, (old) => (old ? { ...old, prints: [...old.prints.filter((p) => p.id !== made.id), made] } : old));
              } catch (e) {
                if (e instanceof ApiError && e.status === 409) refresh(); // another print is running, or the tape changed
                throw e;
              }
              refresh();
              setSticking(true);
            }}
            onFit={async () => {
              client.setQueryData(key, await api.makeLabels(sessionId));
            }}
          />
        )}
      </div>
      {out && sticking && <StickView labels={out.labels} print={print} onDone={() => setSticking(false)} />}
    </div>
  );
}
