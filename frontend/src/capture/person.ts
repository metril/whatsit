import type { User } from "../api/types.ts";

/** Who last used this phone, so photos can be matched to a person even when the server can't be asked. */
export const PERSON_KEY = "whatsit.person";

/** All that is kept of a person: no email, no admin flag. */
export type Person = Pick<User, "id" | "name">;

export const person = {
  remember(user: Person & Partial<User>): void {
    try {
      localStorage.setItem(PERSON_KEY, JSON.stringify({ id: user.id, name: user.name } satisfies Person));
    } catch {
      /* storage refused: nothing to remember with */
    }
  },
  recall(): Person | null {
    try {
      const v = JSON.parse(localStorage.getItem(PERSON_KEY) ?? "null") as Person | null;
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
