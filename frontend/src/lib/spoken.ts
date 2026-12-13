import type { ChatMessage } from "../api/types.ts";

/** The words as heard aloud: parts only, with the cited name for a chip, never a raw [iN] marker. */
export function spoken(message: ChatMessage): string {
  const known = new Map(message.cited.map((c) => [c.id, c.name]));
  return message.parts.map((p) => p.text ?? (p.item ? (known.get(p.item) ?? "") : "")).join("");
}
