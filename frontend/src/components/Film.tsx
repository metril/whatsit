import type { HTMLAttributes, ReactNode } from "react";

/** A black film frame with sprocket holes: used where something is being set up or checked. */
export function Film({ frame, label, small, children, ...rest }: { frame?: string; label?: string; small?: boolean; children: ReactNode } & HTMLAttributes<HTMLElement>) {
  return (
    <section {...rest} className={`film${small ? " film-sm" : ""}`}>
      <div className="film-body">{children}</div>
      {(frame || label) && (
        <p className="film-caption" aria-hidden="true">
          <span>{frame}</span>
          <span>{label}</span>
        </p>
      )}
    </section>
  );
}

/** Wraps text in a red hand-drawn ring, like a frame marked on a contact sheet. */
export function Grease({ children }: { children: ReactNode }) {
  return (
    <span className="grease">
      {children}
      <svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">
        <path d="M52 3C20 0 3 9 4 21s24 17 50 16 43-9 42-20S76 3 40 5" />
      </svg>
    </span>
  );
}

export function Wordmark() {
  return (
    <span className="wordmark">
      <svg viewBox="0 0 64 64" aria-hidden="true">
        <rect width="64" height="64" rx="10" fill="var(--film)" />
        <rect x="12" y="14" width="40" height="36" rx="2" fill="var(--panel)" />
        <circle cx="32" cy="32" r="12" fill="none" stroke="var(--accent)" strokeWidth="5" />
      </svg>
      whatsit
    </span>
  );
}
