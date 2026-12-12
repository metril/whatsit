import type { ButtonHTMLAttributes } from "react";

type Props = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "quiet" | "danger";
  busy?: boolean;
  wide?: boolean;
};

export function Button({ variant = "secondary", busy, wide, className, disabled, ...rest }: Props) {
  const cls = ["btn", variant !== "secondary" && `btn-${variant}`, wide && "btn-wide", className].filter(Boolean).join(" ");
  return <button type="button" {...rest} className={cls} disabled={disabled || busy} aria-busy={busy || undefined} />;
}
