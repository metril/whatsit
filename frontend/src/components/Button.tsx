import type { ComponentProps } from "react";

type Props = ComponentProps<"button"> & {
  variant?: "primary" | "secondary" | "quiet" | "danger";
  busy?: boolean;
  /** Not available right now, but still focusable so focus isn't lost when it turns off. */
  unavailable?: boolean;
  wide?: boolean;
};

/** Busy and unavailable use aria-disabled, not disabled, so a focused button keeps focus. */
export function Button({ variant = "secondary", busy, unavailable, wide, className, disabled, onClick, ...rest }: Props) {
  const cls = ["btn", variant !== "secondary" && `btn-${variant}`, wide && "btn-wide", className].filter(Boolean).join(" ");
  const off = busy || unavailable;
  return (
    <button
      type="button"
      {...rest}
      className={cls}
      disabled={disabled}
      aria-disabled={off || undefined}
      aria-busy={busy || undefined}
      onClick={(e) => (off ? e.preventDefault() : onClick?.(e))}
    />
  );
}
