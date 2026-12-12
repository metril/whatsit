import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useConnections, useSettings } from "../api/query.ts";
import type { Connections, Settings, User } from "../api/types.ts";
import { Grease } from "../components/Film.tsx";
import { Problem } from "../components/Problem.tsx";

interface Step {
  key: string;
  text: string;
  to?: string;
  wait?: string;
}

const NAMES = { homebox: "Homebox", paperless: "Paperless" } as const;

/**
 * Sign-in first, then servers (admins only), then the person's own accounts. Until sign-in is
 * active the person is the temporary setup admin, whose connections would be lost on activation.
 */
function steps(user: User, settings: Settings | undefined, conns: Connections): Step[] {
  const list: Step[] = [];
  const signInPending = user.is_admin && settings !== undefined && !settings.oidc.active;
  if (signInPending) list.push({ key: "s-signin", text: "Set up sign-in", to: "/settings" });
  if (user.is_admin && settings) {
    if (!settings.homebox_url) list.push({ key: "s-homebox", text: "Set the Homebox address", to: "/settings" });
    if (!settings.paperless_url) list.push({ key: "s-paperless", text: "Set the Paperless address", to: "/settings" });
    if (!settings.ai.provider) list.push({ key: "s-ai", text: "Choose an AI service", to: "/settings" });
  }
  if (signInPending) return list;
  for (const service of ["homebox", "paperless"] as const) {
    const c = conns[service];
    if (c.connected) continue;
    if (c.server_configured) list.push({ key: service, text: `Connect your ${NAMES[service]} account`, to: "/connections" });
    else list.push({ key: service, text: `Connect your ${NAMES[service]} account`, wait: user.is_admin ? "Needs the address first" : "Waiting for your admin" });
  }
  return list;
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
    const todo = steps(user, settings.data, conns.data);
    body =
      todo.length === 0 ? (
        <div className="stack-s">
          <p><Grease>All connected</Grease></p>
          <p className="lede">Shooting arrives in the next release.</p>
        </div>
      ) : (
        <div className="stack">
          <p className="lede">Here is what is left before you can start shooting.</p>
          <h2 id="todo-title">Still to do</h2>
          <ol className="todo" aria-labelledby="todo-title">
            {todo.map((s) => (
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
