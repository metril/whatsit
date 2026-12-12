import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

/**
 * Reads one-shot query parameters, then removes them from the address bar so a
 * reload or a shared link doesn't repeat them. Values are only ever shown as text.
 */
export function useFlash<K extends string>(keys: readonly K[]): Record<K, string | null> {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const [values] = useState(() => {
    const params = new URLSearchParams(search);
    return Object.fromEntries(keys.map((k) => [k, params.get(k)])) as Record<K, string | null>;
  });
  useEffect(() => {
    const params = new URLSearchParams(search);
    if (!keys.some((k) => params.has(k))) return;
    keys.forEach((k) => params.delete(k));
    const rest = params.toString();
    navigate({ pathname, search: rest ? `?${rest}` : "" }, { replace: true });
  }, [keys, navigate, pathname, search]);
  return values;
}
