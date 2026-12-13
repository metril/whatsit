import type { DocField } from "../api/types.ts";
import { dollars, longDate } from "./money.ts";

export const FIELD_NAMES: Record<DocField, string> = {
  purchase_date: "Purchase date",
  purchase_from: "Purchase from",
  purchase_price: "Purchase price",
  warranty_expires: "Warranty expires",
  warranty_details: "Warranty details",
};

const DATES: DocField[] = ["purchase_date", "warranty_expires"];

/** A field's value as the person reads it: a price in dollars, a date written out, a lifetime warranty by name. */
export function shownValue(field: DocField, value: string): string {
  if (field === "warranty_expires" && value === "lifetime") return "Lifetime";
  if (field === "purchase_price" && value.trim() !== "" && Number.isFinite(Number(value))) return dollars(Number(value));
  if (DATES.includes(field) && /^\d{4}-\d{2}-\d{2}/.test(value)) return longDate(value.slice(0, 10));
  return value;
}
