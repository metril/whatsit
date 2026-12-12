import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import { api } from "../api/client.ts";
import { Button } from "../components/Button.tsx";
import { Field } from "../components/Field.tsx";
import { Film } from "../components/Film.tsx";
import { CenterScreen } from "../components/Screens.tsx";
import { useAction } from "../lib/useAction.ts";

export function Setup() {
  const client = useQueryClient();
  const [code, setCode] = useState("");
  const { state, run } = useAction();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (state.status === "busy") return;
    const done = await run(() => api.setup(code.trim()));
    if (done) client.setQueryData(["me"], done.value);
  }
  return (
    <CenterScreen>
      <Film frame="01">
        <form className="stack" onSubmit={submit} noValidate>
          <h1>Set up whatsit</h1>
          <p className="lede">Enter the setup code. It is in the container log.</p>
          <Field
            label="Setup code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            error={state.status === "error" ? state.message : null}
          />
          <Button type="submit" variant="primary" wide busy={state.status === "busy"} disabled={!code.trim()}>
            Continue
          </Button>
        </form>
      </Film>
    </CenterScreen>
  );
}
