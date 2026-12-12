/** What a form field becomes in a settings update: undefined = unchanged, null = clear. */
export function textChange(saved: string | null, typed: string): string | null | undefined {
  const next = typed.trim() || null;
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
