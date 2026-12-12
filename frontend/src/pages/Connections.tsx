import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import { api } from "../api/client.ts";
import { useConnections } from "../api/query.ts";
import type { Conn, ConnService } from "../api/types.ts";
import { Button } from "../components/Button.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Field } from "../components/Field.tsx";
import { Film, Grease } from "../components/Film.tsx";
import { Notice } from "../components/Notice.tsx";
import { useAction } from "../lib/useAction.ts";

const INFO: Record<ConnService, { name: string; keyLabel: string; where: string; frame: string }> = {
  homebox: { name: "Homebox", keyLabel: "API key", where: "Create the key in Homebox under Profile, then API Keys.", frame: "01" },
  paperless: { name: "Paperless", keyLabel: "API token", where: "Find the token in Paperless under My Profile, then the API token.", frame: "02" },
};

function Panel({ service, conn }: { service: ConnService; conn: Conn }) {
  const info = INFO[service];
  const client = useQueryClient();
  const [token, setToken] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const connect = useAction();
  const disconnect = useAction();
  const headingId = `conn-${service}`;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setFailure(null);
    const done = await connect.run(() => api.connect(service, token));
    if (!done) return;
    if (done.value.ok) {
      setToken("");
      await client.invalidateQueries({ queryKey: ["connections"] });
    } else {
      setFailure(done.value.message);
    }
  }
  async function remove() {
    setConfirming(false);
    const done = await disconnect.run(() => api.disconnect(service));
    if (done) await client.invalidateQueries({ queryKey: ["connections"] });
  }

  return (
    <Film frame={info.frame} label="Your account" small aria-labelledby={headingId}>
      <div className="stack">
        <h2 id={headingId}>{info.name}</h2>
        <div className="status-line">
          {conn.connected ? <Grease>{conn.account ?? "Connected"}</Grease> : <span className="pending-tag">Not connected</span>}
        </div>
        {!conn.server_configured ? (
          <p className="muted">Your admin hasn't set the {info.name} address yet. Connecting will be possible once they have.</p>
        ) : conn.connected ? (
          <div>
            <Button variant="danger" onClick={() => setConfirming(true)}>Disconnect</Button>
            {disconnect.state.status === "error" && <Notice tone="error">{disconnect.state.message}</Notice>}
          </div>
        ) : (
          <form className="stack-s" onSubmit={submit} noValidate>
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
  return (
    <div className="page page-wide">
      <div className="page-head">
        <h1>Connections</h1>
        <p className="lede">Link your own accounts. Each person uses their own key.</p>
      </div>
      {conns.isError ? (
        <Notice tone="error">{conns.error.message}</Notice>
      ) : !conns.data ? (
        <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div>
      ) : (
        <div className="panels">
          <Panel service="homebox" conn={conns.data.homebox} />
          <Panel service="paperless" conn={conns.data.paperless} />
        </div>
      )}
    </div>
  );
}
