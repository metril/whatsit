import { Button } from "./Button.tsx";
import { Notice } from "./Notice.tsx";

/** A failed load, with Retry. Shown in place of content, or above it when there is older content to keep. */
export function Problem({ error, onRetry }: { error: Error; onRetry: () => void }) {
  return (
    <div className="problem">
      <Notice tone="error">{error.message}</Notice>
      <div><Button onClick={onRetry}>Retry</Button></div>
    </div>
  );
}
