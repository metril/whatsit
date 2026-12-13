import { Component } from "react";
import { useLocation } from "react-router-dom";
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
class Boundary extends Component<{ children: ReactNode; at: string }, { failed: boolean; at: string }> {
  state = { failed: false, at: this.props.at };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  // Another page: try again. The children are not remounted, so a page keeps its state when only its address changes.
  static getDerivedStateFromProps(props: { at: string }, state: { failed: boolean; at: string }) {
    return props.at === state.at ? null : { failed: false, at: props.at };
  }
  render() {
    return this.state.failed ? <Fresh /> : this.props.children;
  }
}

/** Goes back to normal when the person moves to another page. */
export function PageBoundary({ children }: { children: ReactNode }) {
  return <Boundary at={useLocation().pathname}>{children}</Boundary>;
}
