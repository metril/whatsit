import { Link, useNavigate } from "react-router-dom";
import { useAiStatus, useTidies } from "../api/query.ts";
import type { Tidy as TidyT } from "../api/types.ts";
import { AiPause } from "../components/AiPause.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { TidyPicker } from "../components/TidyPicker.tsx";
import { TIDY_KEY, useChosenCollection } from "../lib/useChosenCollection.ts";
import { useOnline } from "../lib/useOnline.ts";

/** Pauses that last until a person fixes them. */
const LASTING = new Set(["ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported"]);

const day = (iso: string) => new Date(iso).toLocaleDateString("en", { month: "short", day: "numeric" });

function summary(t: TidyT) {
  const n = (...s: string[]) => t.items.filter((i) => s.includes(i.state)).length;
  const parts = [`${t.items.length} ${t.items.length === 1 ? "item" : "items"}`];
  if (n("ready")) parts.push(`${n("ready")} ready`);
  if (n("queued", "suggesting")) parts.push(`${n("queued", "suggesting")} waiting`);
  if (n("saved")) parts.push(`${n("saved")} saved`);
  return parts.join(" · ");
}

export function Tidy({ admin = false }: { admin?: boolean }) {
  const { query, list, chosen, choose } = useChosenCollection(TIDY_KEY);
  const status = useAiStatus();
  const online = useOnline();
  const past = useTidies(chosen?.id ?? null);
  const navigate = useNavigate();
  const pause = status.data?.paused ?? null;
  const held = !!pause && LASTING.has(pause.reason);

  return (
    <div className="page tidy">
      <div className="page-head">
        <h1>Tidy</h1>
        <p className="lede">The AI suggests better names, descriptions, tags and places for items you already have. You choose what to keep. Nothing reaches Homebox until you save it.</p>
      </div>

      {query.isError && <Problem error={query.error} onRetry={() => void query.refetch()} />}
      {list?.length === 0 && <Notice tone="error">There is no collection in Homebox yet. Make one there first.</Notice>}
      {!list && !query.isError && <p className="state" role="status">Loading your collections.</p>}

      {list && list.length > 1 && (
        <div className="field find-collection">
          <label htmlFor="tidy-collection">Collection</label>
          <select id="tidy-collection" value={chosen?.id ?? ""} onChange={(e) => choose(e.target.value)}>
            {!chosen && <option value="">Choose a collection</option>}
            {list.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </div>
      )}

      {pause && held && <AiPause pause={pause} admin={admin} />}
      {!online && <Notice>Tidy needs a connection.</Notice>}

      {chosen && (
        <TidyPicker key={chosen.id} collectionId={chosen.id} offline={!online} paused={held} onStarted={(t) => void navigate(`/tidy/${t.id}`)} />
      )}

      {chosen && past.isError && <Problem error={past.error} onRetry={() => void past.refetch()} />}
      {past.data && past.data.length > 0 && (
        <section aria-label="Earlier tidies" className="tidy-past">
          <h2>Earlier</h2>
          <ul className="tidy-earlier">
            {past.data.map((t) => (
              <li key={t.id}>
                <Link to={`/tidy/${t.id}`}>{day(t.created_at)} · {summary(t)}</Link>
                {t.origin === "chat" && <span className="tag"> From chat</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
