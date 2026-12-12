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
import { useDrafts } from "../../lib/drafts.ts";
import { only, textChange } from "../../lib/diff.ts";
import { oidcStash } from "../../lib/oidcStash.ts";
import type { OidcValues } from "../../lib/oidcStash.ts";
import type { SecretDraft } from "../../lib/diff.ts";
import { nav } from "../../lib/nav.ts";
import { useAction } from "../../lib/useAction.ts";
import { useSaveSettings } from "./save.ts";

function PublicAddress({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  const { draft, set, settle } = useDrafts<{ public_url: string }>();
  // Until it is saved, the address in use now is offered.
  const value = draft.public_url ?? settings.public_url ?? window.location.origin;
  const changes: SettingsIn = only({ public_url: textChange(settings.public_url, value, true) });
  // The provider sends the person back to the saved address, where this session has to exist.
  const warnings = settings.oidc.active && settings.public_url && "public_url" in changes
    ? ["The redirect address registered with your sign-in provider must change too, or people will not be able to sign in."]
    : [];
  return (
    <SaveForm
      dirty={Object.keys(changes).length > 0}
      warnings={warnings}
      onSave={async () => {
        const sent = { ...draft };
        await save(changes);
        settle(sent);
      }}
    >
      <Field
        label="Public address"
        type="url"
        inputMode="url"
        autoComplete="off"
        value={value}
        onChange={(e) => set("public_url", e.target.value)}
        hint={
          settings.public_url
            ? "The address people use to open whatsit."
            : "Sign-in needs the address people use to open whatsit. This is filled in from the address you are on now."
        }
      />
    </SaveForm>
  );
}

/** Undefined when either address is not a valid URL. */
function sameOrigin(a: string, b: string): boolean | undefined {
  try {
    return new URL(a).origin === new URL(b).origin;
  } catch {
    return undefined;
  }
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

function Oidc({ settings, publicUrl, restored }: { settings: Settings; publicUrl: string; restored: OidcValues | null }) {
  const o = settings.oidc;
  const { draft, set } = useDrafts<{ issuer: string; clientId: string; group: string; secret: SecretDraft }>();
  const issuer = draft.issuer ?? restored?.issuer ?? o.issuer ?? "";
  const clientId = draft.clientId ?? restored?.clientId ?? o.client_id ?? "";
  const group = draft.group ?? restored?.group ?? o.admin_group ?? "";
  const [asking, setAsking] = useState(false);
  const elsewhere = sameOrigin(nav.origin(), publicUrl) === false;
  const start = useAction();
  const attempt = useRef(0);

  // A new provider or client needs its own secret; the saved one only goes back to what it was saved for.
  const sameClient = issuer.trim() === o.issuer && clientId.trim() === o.client_id;
  const canKeepSaved = o.client_secret.set && sameClient;
  const typed = typeof draft.secret === "string" ? draft.secret.trim() : "";
  const ready = !elsewhere && issuer.trim() && clientId.trim() && group.trim() && (typed !== "" || canKeepSaved);

  function cancel() {
    attempt.current += 1; // a late answer to the abandoned request is ignored
    start.reset();
    oidcStash.clear();
    setAsking(false);
  }
  async function begin() {
    const mine = ++attempt.current;
    const body: { issuer: string; client_id: string; admin_group: string; client_secret?: string } = {
      issuer: issuer.trim(),
      client_id: clientId.trim(),
      admin_group: group.trim(),
    };
    if (typed) body.client_secret = typed;
    oidcStash.save({ issuer: body.issuer, clientId: body.client_id, group: body.admin_group, typedSecret: typed !== "" });
    const done = await start.run(() => api.oidcTest(body));
    if (mine !== attempt.current) return;
    if (done) {
      nav.to(done.value.authorize_url);
    } else {
      oidcStash.clear();
      setAsking(false);
    }
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready) setAsking(true);
  }
  // Asked for again only when the saved secret can't be used, or one had been typed and was not kept.
  const secretHint = !canKeepSaved && o.client_secret.set
    ? "Enter the client secret again: the issuer or client ID changed."
    : restored?.typedSecret
      ? "Enter the client secret again. It is never kept."
      : undefined;
  return (
    <form className="form" onSubmit={submit} noValidate>
      <h3>
        Your sign-in provider {o.active && <Grease>Active</Grease>}
      </h3>
      <RedirectAddress url={`${publicUrl}/api/v1/auth/callback`} />
      <Field label="Issuer address" type="url" inputMode="url" autoComplete="off" value={issuer} onChange={(e) => set("issuer", e.target.value)} placeholder="https://id.example.com" />
      <Field label="Client ID" autoComplete="off" value={clientId} onChange={(e) => set("clientId", e.target.value)} />
      <SecretField label="Client secret" saved={canKeepSaved} draft={draft.secret} onChange={(v) => set("secret", v)} removable={false} hint={secretHint} />
      <Field label="Admin group" autoComplete="off" value={group} onChange={(e) => set("group", e.target.value)} hint="People in this group are admins." />
      <div className="row">
        <Button type="submit" variant="primary" disabled={!ready}>Test sign-in</Button>
      </div>
      {elsewhere && <Notice tone="info">{o.active ? <>Open whatsit at {publicUrl} and sign in there.</> : <>Open whatsit at {publicUrl}, restart it for a new setup code, and continue there.</>}</Notice>}
      {start.state.status === "error" && <Notice tone="error">{start.state.message}</Notice>}
      {asking && (
        <Dialog title="Test sign-in" onClose={cancel}>
          <p>You'll sign in once to prove it works. Nothing changes if it fails.</p>
          <div className="dialog-actions">
            <Button onClick={cancel}>Cancel</Button>
            <Button variant="primary" busy={start.state.status === "busy"} onClick={() => void begin()}>Continue</Button>
          </div>
        </Dialog>
      )}
    </form>
  );
}

export function SignInSection({ settings, restored }: { settings: Settings; restored: OidcValues | null }) {
  return (
    <Section title="Sign-in" intro="People sign in with your own provider. A test sign-in proves it works before anything is switched on.">
      <PublicAddress settings={settings} />
      {settings.public_url && <Oidc settings={settings} publicUrl={settings.public_url} restored={restored} />}
    </Section>
  );
}
