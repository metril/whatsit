import { Component } from "react";
import type { ReactNode } from "react";
import { Button } from "./Button.tsx";

function Fresh() {
  return (
    <div className="page problem fresh">
      <h1 tabIndex={-1} ref={(el) => el?.focus()}>This page needs a fresh copy.</h1>
      <p className="muted">whatsit was updated while this page was open. Reload to carry on.</p>
      <div>
        <Button variant="primary" onClick={() => location.reload()}>Reload</Button>
      </div>
    </div>
  );
}

/** A page whose file can't be fetched (an older version is open) shows this instead of a blank screen. */
export class PageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <Fresh /> : this.props.children;
  }
}
