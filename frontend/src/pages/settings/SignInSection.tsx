import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { api } from "../../api/client.ts";
import type { Settings, SettingsIn } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Dialog } from "../../components/Dialog.tsx";
import { Field } from "../../components/Field.tsx";
import { Grease } from "../../components/Film.tsx";
import { Notice } from "../../components/Notice.tsx";
import { SaveForm } from "../../components/SaveForm.tsx";
import { Section } from "../../components/Section.tsx";
import { SecretField } from "../../components/SecretField.tsx";
import { only, textChange } from "../../lib/diff.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { nav } from "../../lib/nav.ts";
import { useAction } from "../../lib/useAction.ts";
import { useSaveSettings } from "./save.ts";

function PublicAddress({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const [value, setValue] = useState(settings.public_url ?? window.location.origin);
  const changes: SettingsIn = only({ public_url: textChange(settings.public_url, value) });
  return (
    <SaveForm dirty={Object.keys(changes).length > 0} onSave={() => save(changes)}>
      <Field
        label="Public address"
        type="url"
        inputMode="url"
        autoComplete="off"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        hint={
          settings.public_url
            ? "The address people use to open whatsit."
            : "Sign-in needs the address people use to open whatsit. This is filled in from the address you are on now."
        }
      />
    </SaveForm>
  );
}

function RedirectAddress({ url }: { url: string }) {
  const box = useRef<HTMLTextAreaElement>(null);
  const [note, setNote] = useState("");
  async function copy() {
    const el = box.current;
    if (!el) return;
    // Selecting first means it works even where the clipboard API is missing.
    el.focus();
    el.select();
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url);
        setNote("Copied.");
      } else if (document.execCommand?.("copy")) {
        setNote("Copied.");
      } else {
        setNote("Selected. Copy it with your keyboard.");
      }
    } catch {
      setNote("Selected. Copy it with your keyboard.");
    }
  }
  return (
    <div className="stack-s">
      <div className="copy-row">
        <div className="field">
          <label htmlFor="redirect-address">Redirect address</label>
          <textarea id="redirect-address" rows={2} readOnly value={url} onFocus={(e) => e.currentTarget.select()} ref={box} />
        </div>
        <Button onClick={() => void copy()}>Copy</Button>
      </div>
      <p className="hint">Add this as the redirect (callback) address when you register whatsit with your sign-in provider.</p>
      <p className="hint" role="status">{note}</p>
    </div>
  );
}

function Oidc({ settings, publicUrl }: { settings: Settings; publicUrl: string }) {
  const o = settings.oidc;
  const [issuer, setIssuer] = useState(o.issuer ?? "");
  const [clientId, setClientId] = useState(o.client_id ?? "");
  const [group, setGroup] = useState(o.admin_group ?? "");
  const [secret, setSecret] = useState<SecretDraft>(undefined);
  const [asking, setAsking] = useState(false);
  const start = useAction();

  const typed = typeof secret === "string" ? secret.trim() : "";
  const haveSecret = typed !== "" || (o.client_secret.set && secret !== null);
  const ready = issuer.trim() && clientId.trim() && group.trim() && haveSecret;

  async function begin() {
    const body: { issuer: string; client_id: string; admin_group: string; client_secret?: string } = {
      issuer: issuer.trim(),
      client_id: clientId.trim(),
      admin_group: group.trim(),
    };
    if (typed) body.client_secret = typed;
    const done = await start.run(() => api.oidcTest(body));
    if (done) nav.to(done.value.authorize_url);
    else setAsking(false);
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready) setAsking(true);
  }
  return (
    <form className="form" onSubmit={submit} noValidate>
      <h3>
        Your sign-in provider {o.active && <Grease>Active</Grease>}
      </h3>
      <RedirectAddress url={`${publicUrl}/api/v1/auth/callback`} />
      <Field label="Issuer address" type="url" inputMode="url" autoComplete="off" value={issuer} onChange={(e) => setIssuer(e.target.value)} placeholder="https://id.example.com" />
      <Field label="Client ID" autoComplete="off" value={clientId} onChange={(e) => setClientId(e.target.value)} />
      <SecretField label="Client secret" saved={o.client_secret.set} draft={secret} onChange={setSecret} />
      <Field label="Admin group" autoComplete="off" value={group} onChange={(e) => setGroup(e.target.value)} hint="People in this group are admins." />
      <div className="row">
        <Button type="submit" variant="primary" disabled={!ready}>Test sign-in</Button>
      </div>
      {start.state.status === "error" && <Notice tone="error">{start.state.message}</Notice>}
      {asking && (
        <Dialog title="Test sign-in" onClose={() => setAsking(false)}>
          <p>You'll sign in once to prove it works. Nothing changes if it fails.</p>
          <div className="dialog-actions">
            <Button onClick={() => setAsking(false)}>Cancel</Button>
            <Button variant="primary" busy={start.state.status === "busy"} onClick={() => void begin()}>Continue</Button>
          </div>
        </Dialog>
      )}
    </form>
  );
}

export function SignInSection({ settings }: { settings: Settings }) {
  return (
    <Section title="Sign-in" intro="People sign in with your own provider. A test sign-in proves it works before anything is switched on.">
      <PublicAddress settings={settings} />
      {settings.public_url && <Oidc settings={settings} publicUrl={settings.public_url} />}
    </Section>
  );
}
