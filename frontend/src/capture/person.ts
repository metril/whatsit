import type { User } from "../api/types.ts";

/** Who last used this phone, so photos can be matched to a person even when the server can't be asked. */
export const PERSON_KEY = "whatsit.person";

export const person = {
  remember(user: User): void {
    try {
      localStorage.setItem(PERSON_KEY, JSON.stringify(user));
    } catch {
      /* storage refused: nothing to remember with */
    }
  },
  recall(): User | null {
    try {
      const v = JSON.parse(localStorage.getItem(PERSON_KEY) ?? "null") as User | null;
      return v && typeof v.id === "number" ? v : null;
    } catch {
      return null;
    }
  },
  /** Signing out. Never touches the photos. */
  forget(): void {
    try {
      localStorage.removeItem(PERSON_KEY);
    } catch {
      /* nothing to forget */
    }
  },
};
