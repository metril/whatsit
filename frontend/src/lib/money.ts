/** Dollars for people: cents, or "under a cent" for a sliver. */
export function dollars(n: number): string {
  if (n > 0 && n < 0.005) return "<$0.01";
  return `$${n.toFixed(2)}`;
}

/** "2026-12-12" as "12 December 2026". */
export function longDate(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
}

/** A price typed by hand: 0 to 10000 with an optional decimal part. */
export function parsePrice(text: string): number | null {
  const t = text.trim();
  if (!/^\d+(?:\.\d+)?$/.test(t)) return null;
  const n = Number(t);
  return n <= 10000 ? n : null;
}
