import { act, render } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { App } from "../App.tsx";
import { createQueryClient } from "../api/query.ts";
import { seen } from "./location.ts";
import { Probe } from "./Probe.tsx";

export const where = () => ({ ...seen });

export function renderApp(route = "/") {
  const client = createQueryClient();
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <App />
        <Probe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/** Lets pending requests and timers finish inside act, for "nothing should happen" checks. */
export const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 50)); });

/** Buttons that must keep focus use aria-disabled instead of disabled. */
export const isOff = (el: HTMLElement) => el.getAttribute("aria-disabled") === "true";
