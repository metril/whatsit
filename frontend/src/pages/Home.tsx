import { useQueries } from "@tanstack/react-query";
import { useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, pictureUrl } from "../api/client.ts";
import { useCollections, useConnections, useSettings } from "../api/query.ts";
import type { Collection, Connections, Settings, User } from "../api/types.ts";
import { Problem } from "../components/Problem.tsx";

interface Step {
  key: string;
  text: string;
  to?: string;
  wait?: string;
}

const NAMES = { homebox: "Homebox", paperless: "Paperless" } as const;
const RECENT = 8;

/**
 * What stops shooting (`needed`) and what only adds to it (`optional`). Sign-in comes first, then
 * the Homebox server (admins only), then the person's own Homebox account. Until sign-in is active
 * the person is the temporary setup admin, whose connections would be lost on activation.
 */
function steps(user: User, settings: Settings | undefined, conns: Connections): { needed: Step[]; optional: Step[]; signInPending: boolean } {
  const needed: Step[] = [];
  const optional: Step[] = [];
  const signInPending = user.is_admin && settings !== undefined && !settings.oidc.active;
  if (signInPending) needed.push({ key: "s-signin", text: "Set up sign-in", to: "/settings" });
  if (user.is_admin && settings) {
    if (!settings.homebox_url) needed.push({ key: "s-homebox", text: "Set the Homebox address", to: "/settings" });
    if (!settings.paperless_url) optional.push({ key: "s-paperless", text: "Set the Paperless address", to: "/settings" });
    if (!settings.ai.provider) optional.push({ key: "s-ai", text: "Choose an AI service", to: "/settings" });
  }
  for (const service of ["homebox", "paperless"] as const) {
    const c = conns[service];
    if (signInPending) continue;
    const into = service === "homebox" ? needed : optional;
    if (c.connected && !c.needs_reconnect) continue;
    const text = `${c.needs_reconnect ? "Reconnect" : "Connect"} your ${NAMES[service]} account`;
    if (c.server_configured) into.push({ key: service, text, to: "/connections" });
    else into.push({ key: service, text, wait: user.is_admin ? "Needs the address first" : "Waiting for your admin" });
  }
  return { needed, optional, signInPending };
}

function StepList({ title, id, list, hint }: { title: string; id: string; list: Step[]; hint?: string }) {
  return (
    <div className="stack-s">
      <h2 id={id}>{title}</h2>
      {hint && <p className="hint">{hint}</p>}
      <ol className="todo" aria-labelledby={id}>
        {list.map((s) => (
          <li key={s.key}>
            {s.to ? (
              <Link to={s.to}>
                <span>{s.text}</span>
                <span className="go" aria-hidden="true">→</span>
              </Link>
            ) : (
              <div className="waiting">
                <span>{s.text}</span>
                <small className="hint">{s.wait}</small>
              </div>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}

const day = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** The latest sessions in every collection the person can reach, newest first, each with its first photo. */
function Recent({ collections }: { collections: Collection[] }) {
  const results = useQueries({ queries: collections.map((c) => ({ queryKey: ["sessions", c.id], queryFn: () => api.sessions(c.id) })) });
  const failed = results.find((r) => r.isError);
  const loading = results.some((r) => r.isPending);
  const all = results
    .flatMap((r, i) => (r.data ?? []).map((x) => ({ ...x, collection: collections[i].name })))
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, RECENT);
  return (
    <div className="stack-s">
      <h2 id="recent-title">Recent shoots</h2>
      {failed?.error && <Problem error={failed.error} onRetry={() => results.forEach((r) => r.isError && void r.refetch())} />}
      {loading && !failed && <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div>}
      {!loading && !failed && all.length === 0 && <p className="lede">Nothing shot yet. Press Shoot to start.</p>}
      {all.length > 0 && (
        <ul className="recent" aria-labelledby="recent-title">
          {all.map((x) => (
            <li key={x.id}>
              <Link to={`/sessions/${x.id}`}>
                <span className="recent-cover film" aria-hidden="true">
                  <Cover id={x.cover_photo_id} />
                </span>
                <span className="recent-text">
                  <strong>{day(x.created_at)}</strong>
                  <span className="muted">
                    {x.created_by}
                    {collections.length > 1 ? ` · ${x.collection}` : ""}
                  </span>
                </span>
                <span className="recent-count">
                  {x.photo_count} {x.photo_count === 1 ? "photo" : "photos"}
                  {!x.finished && <small className="muted"> · still shooting</small>}
                  {x.to_review > 0 && <small className="muted"> · {x.to_review} to review</small>}
                  {x.to_save > 0 && <small className="muted"> · {x.to_save} to save</small>}
                  {x.to_print > 0 && <small className="muted"> · {x.to_print} {x.to_print === 1 ? "label" : "labels"} to print</small>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Cover({ id }: { id: string | null }) {
  const [broken, setBroken] = useState(false);
  if (!id || broken) return <span className="recent-none" />;
  return <img src={pictureUrl(id, "thumb")} alt="" loading="lazy" onError={() => setBroken(true)} />;
}

function Shooting() {
  const collections = useCollections();
  return (
    <div className="stack">
      <Link className="btn btn-primary shoot-button" to="/shoot">Shoot</Link>
      {collections.isError ? (
        <Problem error={collections.error} onRetry={() => void collections.refetch()} />
      ) : collections.data ? (
        <Recent collections={collections.data.collections} />
      ) : (
        <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div>
      )}
    </div>
  );
}

export function Home({ user }: { user: User }) {
  const conns = useConnections();
  const settings = useSettings(user.is_admin);
  const ready = conns.data && (!user.is_admin || settings.data);
  const failure = conns.error ?? (user.is_admin ? settings.error : null);
  const retry = () => {
    if (conns.isError) void conns.refetch();
    if (settings.isError) void settings.refetch();
  };
  let body: ReactNode = null;
  if (ready) {
    const { needed, optional, signInPending } = steps(user, settings.data, conns.data);
    const canShoot = conns.data.homebox.connected && !signInPending;
    body = (
      <div className="stack">
        {needed.length > 0 && <StepList title="Still to do" id="todo-title" list={needed} hint="Here is what is left before you can start shooting." />}
        {canShoot && <Shooting />}
        {optional.length > 0 && <StepList title="Optional" id="optional-title" list={optional} hint="You can shoot without these." />}
      </div>
    );
  } else if (!failure) {
    body = <div className="skeleton" role="status" aria-label="Loading"><div className="bar" /><div className="bar" /></div>;
  }
  return (
    <div className="page">
      <div className="page-head">
        <h1>Hello, {user.name}</h1>
      </div>
      {failure && <Problem error={failure} onRetry={retry} />}
      {body}
    </div>
  );
}
