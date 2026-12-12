import type { ComponentProps } from "react";

type Props = ComponentProps<"button"> & {
  variant?: "primary" | "secondary" | "quiet" | "danger";
  busy?: boolean;
  wide?: boolean;
};

/** Busy uses aria-disabled, not disabled, so a focused button keeps focus while it works. */
export function Button({ variant = "secondary", busy, wide, className, disabled, onClick, ...rest }: Props) {
  const cls = ["btn", variant !== "secondary" && `btn-${variant}`, wide && "btn-wide", className].filter(Boolean).join(" ");
  return (
    <button
      type="button"
      {...rest}
      className={cls}
      disabled={disabled}
      aria-disabled={busy || undefined}
      aria-busy={busy || undefined}
      onClick={(e) => (busy ? e.preventDefault() : onClick?.(e))}
    />
  );
}
