import type { Check, Draft, DraftsOut, DraftState } from "../api/types.ts";

/** The words on the red marks. The server sends codes; these are the only words a person sees for them. */
export const CHECK_TEXT: Record<Check, string> = {
  size_needed: "Size needed",
  size_unconfirmed: "Check size",
  assortment: "Mixed box",
  ai_unsure: "Not sure",
  duplicate: "Might be a duplicate",
  new_tag: "New tag",
  unchecked: "Not checked for duplicates yet",
};
const ORDER: Check[] = ["size_needed", "size_unconfirmed", "assortment", "ai_unsure", "duplicate", "new_tag", "unchecked"];

/** Every check on any of the drafts, once, in a fixed order. */
export const marksOf = (drafts: Draft[]): Check[] => ORDER.filter((c) => drafts.some((d) => d.checks.includes(c)));

export const SERVICE_NAMES: Record<string, string> = {
  anthropic: "Anthropic",
  openai: "OpenAI",
  gemini: "Gemini",
  ollama: "Ollama",
  openai_compat: "Your OpenAI-compatible server",
};

/** How many groups are read, of how many. A group nobody can read yet (no results for it) still counts in the total. */
export function readCount(results: DraftsOut | undefined, groupIds: string[]): { read: number; total: number } {
  const read = groupIds.filter((id) => results?.groups[id]?.state === "done").length;
  return { read, total: groupIds.length };
}

/** Reasons that wait for a person, so the banner says who can fix them. */
export const NEEDS_A_PERSON = new Set(["ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported"]);

/** The grease-pencil word for a draft that has moved on from "ready". */
export const STATE_TEXT: Partial<Record<DraftState, string>> = {
  approved: "Approved",
  saving: "Saving…",
  saved: "Saved",
  skipped: "Skipped",
  save_failed: "Didn't save",
};
export const STATE_ORDER: DraftState[] = ["save_failed", "saving", "approved", "saved", "skipped"];

/** The sizes already used in a session, most recent first, at most eight. Later items count as more recent. */
export function recentSizes(drafts: Draft[], not?: string): string[] {
  const out: string[] = [];
  for (const d of [...drafts].reverse()) {
    const size = d.size.trim();
    if (d.id !== not && size && !out.includes(size)) out.push(size);
    if (out.length === 8) break;
  }
  return out;
}
