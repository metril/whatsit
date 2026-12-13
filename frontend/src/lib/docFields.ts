import type { DocField } from "../api/types.ts";
import { dollars } from "./money.ts";

export const FIELD_NAMES: Record<DocField, string> = {
  purchase_date: "Purchase date",
  purchase_from: "Purchase from",
  purchase_price: "Purchase price",
  warranty_expires: "Warranty expires",
  warranty_details: "Warranty details",
};

/** A field's value as the person reads it: a price in dollars, a lifetime warranty by name. */
export function shownValue(field: DocField, value: string): string {
  if (value === "lifetime") return "Lifetime";
  if (field === "purchase_price" && value.trim() !== "" && Number.isFinite(Number(value))) return dollars(Number(value));
  return value;
}
