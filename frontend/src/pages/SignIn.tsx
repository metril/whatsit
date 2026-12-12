import { useLocation } from "react-router-dom";
import { loginUrl } from "../api/client.ts";
import { Film } from "../components/Film.tsx";
import { Notice } from "../components/Notice.tsx";
import { CenterScreen } from "../components/Screens.tsx";
import { useFlash } from "../lib/flash.ts";

const MESSAGES: Record<string, string> = {
  denied: "Sign-in was cancelled or refused.",
  unavailable: "The sign-in service can't be reached. Try again in a moment.",
  expired: "That sign-in took too long. Try again.",
  config_changed: "Sign-in settings just changed. Try again.",
  failed: "Sign-in didn't work. Try again, or ask your admin.",
};
const KEYS = ["sign_in_error"] as const;

export function SignIn() {
  const { pathname, search } = useLocation();
  const { sign_in_error: code } = useFlash(KEYS);
  // Unknown codes are never shown as they came: they read as a plain failure.
  const message = code === null ? null : (Object.hasOwn(MESSAGES, code) ? MESSAGES[code] : MESSAGES.failed);
  const rest = new URLSearchParams(search);
  rest.delete("sign_in_error");
  const next = pathname + (rest.size > 0 ? `?${rest}` : "");
  return (
    <CenterScreen>
      <Film frame="01">
        <div className="stack">
          <h1>Welcome back</h1>
          <p className="lede">Sign in to photograph shelves and keep Homebox up to date.</p>
          {message && <Notice tone="error">{message}</Notice>}
          <a className="btn btn-primary btn-wide" href={loginUrl(next)}>Sign in</a>
        </div>
      </Film>
    </CenterScreen>
  );
}
