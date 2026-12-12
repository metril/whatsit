import { useLocation } from "react-router-dom";
import { seen } from "./location.ts";

/** Records the router location so tests can read the address bar. */
export function Probe() {
  const { pathname, search } = useLocation();
  seen.pathname = pathname;
  seen.search = search;
  return null;
}
