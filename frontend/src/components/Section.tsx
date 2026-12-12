import { useId } from "react";
import type { ReactNode } from "react";

export function Section({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <section className="section" aria-labelledby={id}>
      <div className="section-head">
        <h2 id={id}>{title}</h2>
        {intro && <p className="muted">{intro}</p>}
      </div>
      <div className="section-body">{children}</div>
    </section>
  );
}
