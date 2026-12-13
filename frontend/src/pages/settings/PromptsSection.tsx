import { useEffect, useRef, useState } from "react";
import { usePrompts } from "../../api/query.ts";
import type { PromptName } from "../../api/types.ts";
import { Button } from "../../components/Button.tsx";
import { Problem } from "../../components/Problem.tsx";
import { Section } from "../../components/Section.tsx";
import { PromptEditor } from "./PromptEditor.tsx";

const INTRO = "The words that tell the AI what to do. What it must always follow is fixed and shown under each one.";

export function PromptsSection({ admin }: { admin: boolean }) {
  const prompts = usePrompts(admin);
  const [open, setOpen] = useState<PromptName | null>(null);
  const head = useRef<HTMLHeadingElement>(null);
  const back = useRef(false);
  // Back to the list: focus goes to its heading, as the button that opened the editor is gone.
  useEffect(() => {
    if (open === null && back.current) head.current?.focus();
  }, [open]);

  if (!admin) {
    return (
      <Section title="Prompts" intro={INTRO}>
        <p>Only admins can change prompts.</p>
      </Section>
    );
  }
  const view = open ? prompts.data?.find((v) => v.name === open) : undefined;
  return (
    <Section title="Prompts" intro={INTRO}>
      {prompts.isError && <Problem error={prompts.error} onRetry={() => void prompts.refetch()} />}
      {view ? (
        <PromptEditor
          view={view}
          onBack={() => {
            back.current = true;
            setOpen(null);
          }}
        />
      ) : (
        prompts.data && (
          <div className="stack-s">
            <h3 tabIndex={-1} ref={head}>Choose a prompt</h3>
            <ul className="plain prompt-list">
              {prompts.data.map((v) => (
                <li key={v.name} className="prompt-row">
                  <span className="prompt-title">{v.title}</span>
                  <span className="prompt-state">
                    {v.default_improved && <span className="prompt-dot" role="img" aria-label="A newer default is available" />}
                    {v.edited ? "Edited" : "Default"}
                  </span>
                  <Button aria-label={`Edit ${v.title}`} onClick={() => setOpen(v.name)}>Edit</Button>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
    </Section>
  );
}
