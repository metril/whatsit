import { useRef, useState } from "react";
import { api } from "../api/client.ts";
import type { Scan } from "../api/types.ts";
import { Button } from "./Button.tsx";

/**
 * Reads one label. With a live camera the still comes from `takeStill`; without one the phone's own
 * camera takes it. A refusal in `onFound` (it throws) is said in words under the button.
 */
export function ScanButton({ collectionId, label, variant, takeStill, onFound }: { collectionId: string; label: string; variant?: "quiet"; takeStill?: () => Promise<Blob>; onFound: (scan: Scan) => void | Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  const input = useRef<HTMLInputElement>(null);

  async function read(blob: Blob) {
    setBusy(true);
    setSaid("");
    try {
      const found = await api.scan(collectionId, blob);
      if (!found.place && !found.item) setSaid("That code isn't a Homebox label.");
      else await onFound(found);
    } catch (e) {
      setSaid(e instanceof Error ? e.message : "That didn't work. Try again.");
    }
    setBusy(false);
  }
  async function press() {
    if (busy) return;
    if (!takeStill) return input.current?.click();
    setBusy(true); // a second tap while the picture is being taken does nothing
    setSaid("");
    let still: Blob;
    try {
      still = await takeStill();
    } catch {
      setBusy(false);
      return setSaid("The camera isn't ready.");
    }
    await read(still);
  }

  return (
    <div className="scan">
      <Button variant={variant} busy={busy} onClick={() => void press()}>{label}</Button>
      {!takeStill && (
        <input
          ref={input}
          type="file"
          accept="image/*"
          capture="environment"
          className="sr-only"
          data-testid="scan-camera"
          tabIndex={-1}
          aria-hidden="true"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f) void read(f);
          }}
        />
      )}
      <p role="status" className="field-error">{said}</p>
    </div>
  );
}
