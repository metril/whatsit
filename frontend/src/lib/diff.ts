/** Addresses are compared without a trailing slash, as the server stores them. */
const bare = (v: string) => v.trim().replace(/\/+$/, "");

/** What a text field becomes in a settings update: undefined = unchanged, null = clear. */
export function textChange(saved: string | null, typed: string, url = false): string | null | undefined {
  const next = (url ? bare(typed) : typed.trim()) || null;
  return next === saved ? undefined : next;
}

/** Secret state: undefined untouched, "" replace opened but empty, string typed, null remove. */
export type SecretDraft = string | null | undefined;

export function secretChange(draft: SecretDraft): string | null | undefined {
  if (draft === null) return null;
  const typed = draft?.trim();
  return typed ? typed : undefined;
}

/** Drops unchanged fields so a save sends only what the person touched. */
export function only<T extends Record<string, unknown>>(fields: T): Partial<T> {
  return Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== undefined)) as Partial<T>;
}

/** An amount like 5 or 12.50. Empty means no limit; anything else is an error, never a silent clear. */
export function parseLimit(text: string): { ok: true; value: number | null } | { ok: false } {
  const t = text.trim();
  if (t === "") return { ok: true, value: null };
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return { ok: false };
  return { ok: true, value: Number(t) };
}
