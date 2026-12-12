import { useState } from "react";
import { useAiStatus } from "../api/query.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";

/** What leaves the app with a photo, in the server's own words. Shown as a list in Settings and behind a button on the sheet. */
export function WhatsSent({ inline }: { inline?: boolean }) {
  const { data } = useAiStatus();
  const [open, setOpen] = useState(false);
  if (!data) return null;
  const list = (
    <ul className="sends" aria-label="What is sent">
      {data.sends.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
  if (inline) return list;
  return (
    <>
      <button type="button" className="linklike" onClick={() => setOpen(true)}>What&apos;s sent?</button>
      {open && (
        <Dialog title="What's sent to the AI service" onClose={() => setOpen(false)}>
          {list}
          <Button onClick={() => setOpen(false)}>Close</Button>
        </Dialog>
      )}
    </>
  );
}
