import { render } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { App } from "../App.tsx";
import { createQueryClient } from "../api/query.ts";
import { seen } from "./location.ts";
import { Probe } from "./Probe.tsx";

export const where = () => ({ ...seen });

export function renderApp(route = "/") {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[route]}>
        <App />
        <Probe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
