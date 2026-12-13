import { useEffect, useState } from "react";
import { useHealth, useMe, useSettings } from "../api/query.ts";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { useFlash } from "../lib/flash.ts";
import { oidcStash } from "../lib/oidcStash.ts";
import { AiSection } from "./settings/AiSection.tsx";
import { FieldRulesSection } from "./settings/FieldRulesSection.tsx";
import { PromptsSection } from "./settings/PromptsSection.tsx";
import { PhotosSection } from "./settings/PhotosSection.tsx";
import { LabelMakerSection } from "./settings/LabelMakerSection.tsx";
import { ServersSection } from "./settings/ServersSection.tsx";
import { SignInSection } from "./settings/SignInSection.tsx";

const KEYS = ["oidc_test", "message"] as const;

export function Settings() {
  const settings = useSettings();
  const health = useHealth();
  const me = useMe();
  const { oidc_test: test, message } = useFlash(KEYS);
  // After a failed test the form comes back as it was (minus the secret); then the copy is forgotten.
  const [restored] = useState(() => (test === "error" ? oidcStash.read() : null));
  useEffect(() => oidcStash.clear(), []);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Settings</h1>
        {test === "ok" && <Notice tone="ok">Sign-in test passed. People can now sign in with your provider.</Notice>}
        {test === "error" && <Notice tone="error">{message || "The sign-in test didn't work."}</Notice>}
      </div>
      {settings.isError && <Problem error={settings.error} onRetry={() => void settings.refetch()} />}
      {settings.data ? (
        <div>
          <SignInSection settings={settings.data} restored={restored} />
          <ServersSection settings={settings.data} />
          <AiSection settings={settings.data} />
          <PromptsSection admin={me.data?.user?.is_admin === true} />
          <FieldRulesSection settings={settings.data} />
          <PhotosSection settings={settings.data} />
          <LabelMakerSection settings={settings.data} />
        </div>
      ) : (
        !settings.isError && <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /><div className="bar sm" /></div>
      )}
      {health.data && <p className="foot">whatsit {health.data.version}</p>}
    </div>
  );
}
