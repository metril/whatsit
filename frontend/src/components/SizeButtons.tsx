import type { Check } from "../api/types.ts";
import { Button } from "./Button.tsx";

/** The quick ways to settle a size: none, the one that was read, or one already used in this session. */
export function SizeButtons({
  checks,
  size,
  recent,
  onNoSize,
  onConfirm,
  onPick,
}: {
  checks: Check[];
  size: string;
  /** Sizes used in this session, most recent first; at most eight are shown. */
  recent: string[];
  onNoSize: () => void;
  onConfirm: () => void;
  onPick: (size: string) => void;
}) {
  const sizes = recent.slice(0, 8);
  const needed = checks.includes("size_needed");
  const unconfirmed = checks.includes("size_unconfirmed");
  if (!needed && !unconfirmed && sizes.length === 0) return null;
  return (
    <div className="size-buttons">
      {needed && <Button onClick={onNoSize}>It has no size</Button>}
      {unconfirmed && size && <Button variant="primary" onClick={onConfirm}>Confirm {size}</Button>}
      {sizes.length > 0 && (
        <div role="group" aria-label="Sizes used here" className="size-recent">
          {sizes.map((s) => (
            <Button key={s} onClick={() => onPick(s)}>{s}</Button>
          ))}
        </div>
      )}
    </div>
  );
}
