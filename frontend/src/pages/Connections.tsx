import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { api } from "../api/client.ts";
import { Link } from "react-router-dom";
import { useConnections, useMe, useSettings } from "../api/query.ts";
import type { Conn, ConnService } from "../api/types.ts";
import { Button } from "../components/Button.tsx";
import { DocumentChoices } from "../components/DocumentChoices.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Field } from "../components/Field.tsx";
import { Film, Grease } from "../components/Film.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { useAction } from "../lib/useAction.ts";

const INFO: Record<ConnService, { name: string; keyLabel: string; where: string; frame: string }> = {
  homebox: { name: "Homebox", keyLabel: "API key", where: "Create the key in Homebox under Profile, then API Keys. If you set no expiry, Homebox ends the key after 30 days.", frame: "01" },
  paperless: { name: "Paperless", keyLabel: "API token", where: "Find the token in Paperless under My Profile, then the API token.", frame: "02" },
};

function Panel({ service, conn, admin, signInPending }: { service: ConnService; conn: Conn; admin: boolean; signInPending: boolean }) {
  const info = INFO[service];
  const client = useQueryClient();
  const [token, setToken] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const connect = useAction();
  const disconnect = useAction();
  const headingId = `conn-${service}`;
  const heading = useRef<HTMLHeadingElement>(null);
  const [said, setSaid] = useState<"connected" | "disconnected" | null>(null);

  // Only if focus was lost or is still in this panel: never pull it away from something else the person moved to.
  function moveFocus() {
    const at = document.activeElement;
    const panel = heading.current?.closest("section");
    if (at === document.body || (panel && panel.contains(at))) heading.current?.focus();
  }

  // A new key or none changes which collections and places this person may see.
  async function refresh() {
    await client.invalidateQueries({ queryKey: ["connections"] });
    if (service === "homebox") {
      client.removeQueries({ queryKey: ["collections"] });
      client.removeQueries({ queryKey: ["places"] });
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (connect.state.status === "busy") return;
    setFailure(null);
    const done = await connect.run(() => api.connect(service, token));
    if (!done) return;
    if (done.value.ok) {
      setToken("");
      setSaid("connected");
      await refresh();
      moveFocus(); // the form that had focus is gone
    } else {
      setFailure(done.value.message);
    }
  }
  async function remove() {
    if (disconnect.state.status === "busy") return;
    setConfirming(false);
    const done = await disconnect.run(() => api.disconnect(service));
    if (!done) return;
    setSaid("disconnected");
    await refresh();
    moveFocus();
  }

  return (
    <Film frame={info.frame} small aria-labelledby={headingId}>
      <div className="stack">
        <h2 id={headingId} ref={heading} tabIndex={-1}>{info.name}</h2>
        <div className="status-line">
          {conn.connected && conn.needs_reconnect ? (
            <span className="pending-tag">Needs a new key</span>
          ) : conn.connected ? (
            <Grease>{conn.account ?? "Connected"}</Grease>
          ) : (
            <span className="pending-tag">Not connected</span>
          )}
        </div>
        <p className="sr-only" role="status">
          {said === "connected" && `Connected to ${info.name}${conn.account ? ` as ${conn.account}` : ""}.`}
          {said === "disconnected" && `Disconnected from ${info.name}.`}
        </p>
        {signInPending ? (
          <p className="muted">Set up sign-in first, then connect your own account. <Link to="/settings">Open&nbsp;Settings</Link></p>
        ) : !conn.server_configured ? (
          admin ? (
            <p className="muted">The {info.name} address isn't set yet. <Link to="/settings">Set it in Settings</Link>, then connect here.</p>
          ) : (
            <p className="muted">Your admin hasn't set the {info.name} address yet. Connecting will be possible once they have.</p>
          )
        ) : conn.connected && !conn.needs_reconnect ? (
          <div>
            <Button variant="danger" busy={disconnect.state.status === "busy"} onClick={() => setConfirming(true)}>Disconnect</Button>
            {disconnect.state.status === "error" && <Notice tone="error">{disconnect.state.message}</Notice>}
            {service === "paperless" && <DocumentChoices />}
          </div>
        ) : (
          <form className="stack-s" onSubmit={submit} noValidate>
            {conn.needs_reconnect && (
              <Notice tone="error">{info.name} no longer accepts this key. It may have expired. Create a new one and paste it here.</Notice>
            )}
            <Field
              label={info.keyLabel}
              type="password"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              value={token}
              onChange={(e) => setToken(e.target.value)}
              hint={info.where}
            />
            <div className="row">
              <Button type="submit" variant="primary" busy={connect.state.status === "busy"} disabled={!token.trim()}>
                {connect.state.status === "busy" ? "Checking…" : "Connect"}
              </Button>
            </div>
            {failure && <Notice tone="error">{failure}</Notice>}
            {connect.state.status === "error" && <Notice tone="error">{connect.state.message}</Notice>}
            {conn.needs_reconnect && (
              <div>
                <Button variant="danger" busy={disconnect.state.status === "busy"} onClick={() => setConfirming(true)}>Disconnect instead</Button>
                {disconnect.state.status === "error" && <Notice tone="error">{disconnect.state.message}</Notice>}
              </div>
            )}
          </form>
        )}
      </div>
      {confirming && (
        <Dialog title={`Disconnect ${info.name}?`} onClose={() => setConfirming(false)}>
          <p>whatsit will forget your {info.name} key. You can connect again whenever you like.</p>
          <div className="dialog-actions">
            <Button data-autofocus onClick={() => setConfirming(false)}>Cancel</Button>
            <Button variant="danger" onClick={() => void remove()}>Disconnect</Button>
          </div>
        </Dialog>
      )}
    </Film>
  );
}

export function Connections() {
  const conns = useConnections();
  const admin = useMe().data?.user?.is_admin ?? false;
  // The temporary setup admin can't keep a connection: it is gone once sign-in is active.
  const settings = useSettings(admin);
  const signInPending = admin && settings.data !== undefined && !settings.data.oidc.active;
  const waiting = admin && !settings.data && !settings.isError;
  return (
    <div className="page">
      <div className="page-head">
        <h1>Connections</h1>
        <p className="lede">Link your own accounts. Each person uses their own key.</p>
      </div>
      {conns.isError && <Problem error={conns.error} onRetry={() => void conns.refetch()} />}
      {conns.data && !waiting ? (
        <div className="panels">
          <Panel service="homebox" conn={conns.data.homebox} admin={admin} signInPending={signInPending} />
          <Panel service="paperless" conn={conns.data.paperless} admin={admin} signInPending={signInPending} />
        </div>
      ) : (
        !conns.isError && <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>
      )}
    </div>
  );
}
