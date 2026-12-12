import { useHealth, useSettings } from "../api/query.ts";
import { Notice } from "../components/Notice.tsx";
import { useFlash } from "../lib/flash.ts";
import { AiSection } from "./settings/AiSection.tsx";
import { LabelMakerSection } from "./settings/LabelMakerSection.tsx";
import { ServersSection } from "./settings/ServersSection.tsx";
import { SignInSection } from "./settings/SignInSection.tsx";

const KEYS = ["oidc_test", "message"] as const;

export function Settings() {
  const settings = useSettings();
  const health = useHealth();
  const { oidc_test: test, message } = useFlash(KEYS);
  return (
    <div className="page page-wide">
      <div className="page-head">
        <h1>Settings</h1>
        {test === "ok" && <Notice tone="ok">Sign-in test passed. People can now sign in with your provider.</Notice>}
        {test === "error" && <Notice tone="error">{message || "The sign-in test didn't work."}</Notice>}
      </div>
      {settings.isError ? (
        <Notice tone="error">{settings.error.message}</Notice>
      ) : !settings.data ? (
        <div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /><div className="bar sm" /></div>
      ) : (
        <div>
          <SignInSection settings={settings.data} />
          <ServersSection settings={settings.data} />
          <AiSection settings={settings.data} />
          <LabelMakerSection settings={settings.data} />
        </div>
      )}
      {health.data && <p className="foot">whatsit {health.data.version}</p>}
    </div>
  );
}
