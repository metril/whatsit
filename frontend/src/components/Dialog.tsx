import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";

const FOCUSABLE = 'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])';

/** Modal: keeps Tab inside, closes on Escape, and gives focus back to what opened it. */
export function Dialog({
  title,
  onClose,
  children,
  tall,
  focusSelf,
  full,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** A sheet that fills most of a phone's height and becomes a dialog only from 900px. */
  tall?: boolean;
  /** Start with focus on the dialog itself, for content that decides where focus goes. */
  focusSelf?: boolean;
  /** Fills the screen at every size. */
  full?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    // In page order (a selector list does not promise it everywhere).
    const items = () =>
      [...(box.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])].sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
    const target = focusSelf ? box.current : (box.current?.querySelector<HTMLElement>("[data-autofocus]") ?? items()[0]);
    (target ?? box.current)?.focus();

    // On the document, not the box: focus can end up on the page body, and Escape and Tab must still work.
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        close.current();
        return;
      }
      if (e.key !== "Tab" || !box.current) return;
      const list = items();
      if (list.length === 0) return e.preventDefault();
      const active = document.activeElement;
      const inside = box.current.contains(active);
      if (!inside) {
        e.preventDefault();
        (e.shiftKey ? list[list.length - 1] : list[0]).focus();
      } else if (e.shiftKey && (active === list[0] || active === box.current)) {
        e.preventDefault();
        list[list.length - 1].focus();
      } else if (!e.shiftKey && active === list[list.length - 1]) {
        e.preventDefault();
        list[0].focus();
      }
    }
    function onFocusIn(e: FocusEvent) {
      if (box.current && e.target instanceof Node && !box.current.contains(e.target)) (items()[0] ?? box.current).focus();
    }
    document.addEventListener("keydown", onKey);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("focusin", onFocusIn);
      opener?.focus();
    };
  }, [focusSelf]);

  return createPortal(
    <div className={full ? "scrim scrim-full" : tall ? "scrim scrim-tall" : "scrim"} onMouseDown={(e) => e.target === e.currentTarget && close.current()}>
      <div className={full ? "dialog dialog-full" : tall ? "dialog dialog-tall" : "dialog"} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} ref={box}>
        <h2 id={titleId}>{title}</h2>
        {children}
      </div>
    </div>,
    document.body,
  );
}
