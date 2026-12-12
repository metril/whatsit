import type { ReactNode } from "react";
import { Button } from "./Button.tsx";
import { Film, Wordmark } from "./Film.tsx";

export function CenterScreen({ children }: { children: ReactNode }) {
  return (
    <main className="center">
      <div className="center-inner">
        <Wordmark />
        {children}
      </div>
    </main>
  );
}

export function Loading() {
  return (
    <CenterScreen>
      <div className="skeleton" role="status" aria-label="Loading">
        <div className="bar lg" />
        <div className="bar" />
        <div className="bar sm" />
      </div>
    </CenterScreen>
  );
}

export function Unreachable({ offline, message, onRetry }: { offline: boolean; message: string; onRetry: () => void }) {
  return (
    <CenterScreen>
      <Film frame="ERR" label={offline ? "No signal" : "Problem"}>
        <div className="stack">
          <h1>{offline ? "Can't reach whatsit" : "Something went wrong"}</h1>
          <p className="lede" role="alert">
            {offline ? "The server can't be reached. Check your connection, then try again." : message}
          </p>
          <Button variant="primary" wide onClick={onRetry}>Retry</Button>
        </div>
      </Film>
    </CenterScreen>
  );
}
